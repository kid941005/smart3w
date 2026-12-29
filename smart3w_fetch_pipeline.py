"""In-process fetch pipeline: HTTP engines, browser fallback, parsing and compression.

热路径抓取不再为每个静态页面派生多个短命 Python 进程：HTTP 抓取、页面元数据、
文档解析与正文压缩都在当前进程中完成，仅在确实需要浏览器渲染时启动 scrapling。
安全策略、逐跳 SSRF/robots/DNS 固定、条件请求和最终 URL 复检仍由既有模块统一负责。
"""

from __future__ import annotations

import importlib.util
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any

from smart3w_dates import extract_page_metadata
from smart3w_document import DocumentError, NotADocument, extract_document_file
from smart3w_fetch_utils import FetchWaitCancelled, allows_with_budget
from smart3w_page_quality import assess_page_quality
from smart3w_redact import redact_secrets
from smart3w_url_utils import url_policy_error

SCRIPT_DIR = Path(__file__).resolve().parent / "scripts"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
DOCUMENT_TYPES = frozenset(
    {
        "application/pdf",
        "application/msword",
        "application/vnd.ms-excel",
        "application/vnd.ms-powerpoint",
        "text/csv",
        "application/csv",
    }
)
DOCUMENT_SUFFIXES = (".pdf", ".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt", ".csv")


class PipelineError(RuntimeError):
    """进程内抓取失败；error_code 与 MCP FetchError 子类保持一致。"""

    def __init__(self, message: str, error_code: str = "FETCH_FAILED") -> None:
        super().__init__(redact_secrets(message))
        self.error_code = error_code


class PipelineCancelled(PipelineError):
    def __init__(self, message: str = "抓取已取消") -> None:
        super().__init__(message, "FETCH_CANCELLED")


class PipelineTimeout(PipelineError):
    def __init__(self, message: str) -> None:
        super().__init__(message, "FETCH_TIMEOUT")


@lru_cache(maxsize=1)
def _engine() -> Any:
    path = SCRIPT_DIR / "smart3w_http.py"
    spec = importlib.util.spec_from_file_location("smart3w_http_engine", path)
    if spec is None or spec.loader is None:
        raise PipelineError(f"无法加载 HTTP 抓取器: {path}", "FETCH_UNAVAILABLE")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(minimum, value)


def _max_redirects() -> int:
    return _env_int("SMART3W_MAX_REDIRECTS", 10, 0)


def _user_agent() -> str:
    return (os.getenv("SMART3W_USER_AGENT") or DEFAULT_USER_AGENT).strip() or DEFAULT_USER_AGENT


def _raise_if_stopped(cancel_event: threading.Event | None, deadline: float | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise PipelineCancelled()
    if deadline is not None and time.monotonic() >= deadline:
        raise PipelineTimeout("请求预算已耗尽，抓取已停止")


def _attempt_timeout(timeout: int, deadline: float | None) -> int:
    if deadline is None:
        return max(1, int(timeout))
    left = deadline - time.monotonic()
    if left <= 0:
        raise PipelineTimeout("请求预算已耗尽，抓取已停止")
    return max(1, min(int(timeout), int(left) or 1))


def _read_meta(path: str) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _sleep_backoff(
    attempt: int,
    meta_path: str,
    cancel_event: threading.Event | None,
    deadline: float | None,
    base_override_ms: int = 0,
) -> None:
    base = base_override_ms or _env_int("SMART3W_RETRY_BASE_MS", 500, 0)
    cap = _env_int("SMART3W_RETRY_MAX_MS", 8000, 0)
    retry_after_cap = _env_int("SMART3W_RETRY_AFTER_MAX_MS", 30000, 0)
    shift = min(max(attempt - 1, 0), 6)
    delay_ms = min(base * (1 << shift), cap)
    low = delay_ms // 2
    jittered = low + random.randint(0, max(0, delay_ms - low)) if delay_ms > 0 else 0
    try:
        retry_after = int(_read_meta(meta_path).get("retry_after") or 0)
    except (TypeError, ValueError):
        retry_after = 0
    if 0 < retry_after <= 300:
        jittered = max(jittered, min(retry_after * 1000, retry_after_cap))
    if jittered <= 0:
        return
    delay = jittered / 1000.0
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PipelineTimeout("请求预算已耗尽，抓取已停止")
        delay = min(delay, remaining)
    if cancel_event is not None:
        if cancel_event.wait(delay):
            raise PipelineCancelled()
    else:
        time.sleep(delay)
    _raise_if_stopped(cancel_event, deadline)


def _is_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    return "Timeout" in type(exc).__name__


def _http_via(
    engine_name: str,
    url: str,
    out_path: str,
    effective_path: str,
    http_meta_path: str,
    *,
    timeout: int,
    max_attempts: int,
    accept_html: bool,
    conditional: dict[str, str],
    cancel_event: threading.Event | None,
    deadline: float | None,
    robots_checker: object | None,
) -> tuple[str, str, str]:
    """返回 (status, method, detail)；status = ok | not_modified | failed | unavailable。"""
    engine = _engine()
    method = "python-http" if engine_name == "python" else "curl"
    last_error = ""
    for attempt in range(1, max_attempts + 1):
        _raise_if_stopped(cancel_event, deadline)
        Path(out_path).unlink(missing_ok=True)
        Path(http_meta_path).unlink(missing_ok=True)
        try:
            content_type = engine.fetch_url(
                url,
                out_path,
                timeout=_attempt_timeout(timeout, deadline),
                user_agent=_user_agent(),
                max_redirects=_max_redirects(),
                effective_url_path=effective_path,
                respect_robots=robots_checker is not None,
                engine=engine_name,
                if_none_match=conditional.get("if_none_match", ""),
                if_modified_since=conditional.get("if_modified_since", ""),
                http_meta_path=http_meta_path,
                robots_checker=robots_checker,
                accept_html=accept_html,
            )
            if Path(out_path).is_file() and Path(out_path).stat().st_size > 0:
                return "ok", method, str(content_type or "")
            last_error = "上游返回空内容"
        except engine.HTTPNotModified:
            return "not_modified", method, ""
        except engine.BlockedURLError as exc:
            detail = redact_secrets(str(exc))
            # 只信引擎的结构化拒绝原因；白名单错误文本可能包含含 robots 的主机名。
            code = "ROBOTS_BLOCKED" if getattr(exc, "reason", "") == "robots" else "SSRF_BLOCKED"
            raise PipelineError(f"URL 被安全策略拒绝: {detail}", code) from exc
        except engine.HTTPXUnavailable as exc:
            return "unavailable", method, redact_secrets(str(exc))
        except Exception as exc:  # noqa: BLE001 - 单个引擎失败按既有降级链继续
            last_error = redact_secrets(str(exc)) or type(exc).__name__
            if _is_timeout_error(exc):
                last_error = f"抓取超时: {last_error}"
        if attempt < max_attempts:
            _sleep_backoff(attempt + 1, http_meta_path, cancel_event, deadline)
    return "failed", method, last_error


def _attach_windows_job(proc: subprocess.Popen) -> int | None:
    """把浏览器抓取子进程放入 Windows Job Object，退出后仍可清理整棵进程树。

    taskkill /T 只对仍存活的组长有效；抓取器异常退出后，Chrome 等孙进程会
    脱离父子关系继续驻留。Job Object 会跟踪后代进程，关闭句柄或显式终止作业
    都能回收它们，即使组长已经退出。
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimits),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        win_dll = getattr(ctypes, "WinDLL", None)
        if win_dll is None:
            return None
        kernel32 = win_dll("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _ExtendedLimits()
        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE：即使宿主异常结束，关闭最后一个句柄也会回收整组进程。
        info.BasicLimitInformation.LimitFlags = 0x2000
        if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            kernel32.CloseHandle(job)
            return None
        handle = getattr(proc, "_handle", None)
        if handle is None or not kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(int(handle))):
            kernel32.CloseHandle(job)
            return None
        return int(job)
    except Exception:  # noqa: BLE001 - 作业对象不可用时退回 taskkill，不影响抓取
        return None


def _terminate_windows_job(job_handle: int) -> None:
    try:
        import ctypes
        from ctypes import wintypes

        win_dll = getattr(ctypes, "WinDLL", None)
        if win_dll is None:
            return
        kernel32 = win_dll("kernel32", use_last_error=True)
        kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.TerminateJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.TerminateJobObject(wintypes.HANDLE(job_handle), 1)
        kernel32.CloseHandle(wintypes.HANDLE(job_handle))
    except Exception:  # noqa: BLE001
        pass


def _terminate_process_tree(proc: subprocess.Popen) -> None:
    """清理抓取子进程及其后代；组长已退出时仍要回收残留的浏览器/渲染进程。"""
    job_handle = getattr(proc, "_smart3w_job_handle", None)
    if job_handle is not None:
        try:
            setattr(proc, "_smart3w_job_handle", None)
        except Exception:  # noqa: BLE001
            pass
        _terminate_windows_job(job_handle)
        try:
            if proc.poll() is None:
                proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return
    leader_alive = proc.poll() is None
    if os.name == "nt":
        if not leader_alive:
            return
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=5)
            try:
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
            return
        except (OSError, subprocess.TimeoutExpired, AttributeError):
            pass
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return

    import signal

    killpg = getattr(os, "killpg", None)
    pgid = getattr(proc, "_smart3w_pgid", None)
    if pgid is None:
        try:
            getpgid = getattr(os, "getpgid", None)
            if getpgid is not None:
                pgid = getpgid(proc.pid)
        except (ProcessLookupError, PermissionError, OSError):
            pgid = None
    if pgid is None:
        if not leader_alive:
            return
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return

    def _group_alive() -> bool:
        if killpg is None:
            return False
        try:
            killpg(pgid, 0)
            return True
        except ProcessLookupError:
            return False
        except (PermissionError, OSError):
            return True

    if killpg is not None:
        try:
            killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            if leader_alive:
                try:
                    proc.terminate()
                except OSError:
                    pass
    if leader_alive:
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            # 仅杀组长可能留下浏览器/渲染进程等其他同组进程；宽限期后强制清理整个进程组。
            if killpg is not None:
                try:
                    sigkill = getattr(signal, "SIGKILL", None)
                    if sigkill is not None:
                        killpg(pgid, sigkill)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
            return
    # 组长已退出（或已被回收）后，进程组里仍可能有孙进程；给宽限期再升级 SIGKILL。
    if _group_alive():
        deadline = time.monotonic() + 2
        while _group_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        if _group_alive() and killpg is not None:
            try:
                sigkill = getattr(signal, "SIGKILL", None)
                if sigkill is not None:
                    killpg(pgid, sigkill)
            except (ProcessLookupError, PermissionError, OSError):
                pass


# 子进程环境白名单：只传递运行必需项与抓取/浏览器明确需要的配置，
# 避免把任意 *_API_KEY/*_TOKEN/*_SECRET 或 MCP 鉴权凭据下发给 curl/scrapling/Chrome。
_SENSITIVE_ENV_NAME_RE = re.compile(
    r"(?i)(?:_API_?KEY|APIKEY|_ACCESS_KEY|_PRIVATE_KEY|TOKEN|SECRET|BEARER|PASSWORD|PASSWD)"
)
_FORBIDDEN_ENV_NAMES = frozenset(
    {
        "SMART3W_AUTH_TOKEN",
        "SMART3W_AUTH_TOKENS",
        "SMART3W_PROVIDER_CONFIG_FILE",
    }
)
_CHILD_ENV_EXACT = frozenset(
    {
        # OS / shell / 临时目录 / 用户目录
        "PATH",
        "PATHEXT",
        "SystemRoot",
        "SystemDrive",
        "windir",
        "ComSpec",
        "OS",
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMW6432",
        "COMMONPROGRAMFILES",
        "COMMONPROGRAMFILES(X86)",
        "PUBLIC",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "PROCESSOR_LEVEL",
        "PROCESSOR_REVISION",
        # Linux/桌面浏览器运行所需
        "USER",
        "LOGNAME",
        "SHELL",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "XDG_RUNTIME_DIR",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "DBUS_SESSION_BUS_ADDRESS",
        "LD_LIBRARY_PATH",
        "DYLD_LIBRARY_PATH",
        "FONTCONFIG_PATH",
        # locale / 时区
        "LANG",
        "LANGUAGE",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "LC_TIME",
        "LC_NUMERIC",
        "LC_MONETARY",
        "LC_COLLATE",
        "TZ",
        # Python / 虚拟环境
        "VIRTUAL_ENV",
        "VIRTUAL_ENV_PROMPT",
        "CONDA_PREFIX",
        "CONDA_DEFAULT_ENV",
        "PYTHONIOENCODING",
        # 代理 / 证书
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
        # Playwright / 浏览器
        "PLAYWRIGHT_BROWSERS_PATH",
        "PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH",
        "SMART3W_CHROME_PATH",
    }
)
_CHILD_ENV_UPPER_EXACT = frozenset(key.upper() for key in _CHILD_ENV_EXACT)
_CHILD_ENV_PREFIXES = ("PYTHON", "LC_", "PLAYWRIGHT_")
# 仅传递抓取/浏览器确实需要的 SMART3W_* 配置；不包含任何凭据或 MCP 服务配置。
_CHILD_ENV_SMART3W = frozenset(
    {
        "SMART3W_PYTHON",
        "SMART3W_PROXY_URL",
        "SMART3W_SSL_VERIFY",
        "SMART3W_ALLOW_PRIVATE_IPS",
        "SMART3W_ALLOW_UNRESOLVED",
        "SMART3W_ALLOWED_HOSTS",
        "SMART3W_TRUST_PROXY_DNS",
        "SMART3W_DNS_PIN",
        "SMART3W_DNS_TIMEOUT",
        "SMART3W_DNS_CACHE_TTL",
        "SMART3W_MAX_DOWNLOAD_BYTES",
        "SMART3W_MAX_REDIRECTS",
        "SMART3W_RETRY_BASE_MS",
        "SMART3W_RETRY_MAX_MS",
        "SMART3W_RETRY_AFTER_MAX_MS",
        "SMART3W_RESPECT_ROBOTS",
        "SMART3W_ACCEPT_HTML",
        "SMART3W_TMP_DIR",
        "SMART3W_USER_AGENT",
        "SMART3W_CHROME",
        "SMART3W_CHROME_PATH",
        "SEARXNG_INSTANCE",
    }
)


def is_sensitive_env_name(name: str) -> bool:
    """判断环境变量名是否像凭据，绝不能下发给子进程。"""
    upper = str(name).upper()
    if upper in _FORBIDDEN_ENV_NAMES:
        return True
    return _SENSITIVE_ENV_NAME_RE.search(upper) is not None


def merge_child_env(base: dict[str, str], extra: dict[str, str] | None) -> dict[str, str]:
    """合并显式覆盖项；即使调用方误传敏感键名也会被过滤。"""
    if not extra:
        return base
    for key, value in extra.items():
        if not isinstance(key, str) or value is None:
            continue
        if is_sensitive_env_name(key):
            continue
        base[key] = str(value)
    return base


def build_child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """按白名单构造抓取/浏览器子进程环境，并过滤任何敏感凭据变量。"""
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        if is_sensitive_env_name(key):
            continue
        upper = key.upper()
        if upper in _CHILD_ENV_UPPER_EXACT or upper in _CHILD_ENV_SMART3W or upper.startswith(_CHILD_ENV_PREFIXES):
            env[key] = value
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return merge_child_env(env, extra)


def _browser_env() -> dict[str, str]:
    return build_child_env()


def _browser_once(
    kind: str,
    url: str,
    out_path: str,
    effective_path: str,
    *,
    timeout: int,
    cancel_event: threading.Event | None,
    deadline: float | None,
) -> tuple[int, str]:
    # scrapling 按输出后缀选择格式：.md 输出 Markdown，.html 才保留原始 DOM。
    # 后处理（元数据、文档识别、正文压缩）面向 HTML，所以子进程始终写 HTML
    # 暂存文件，成功后再原子替换到调用方指定的 out_path。
    browser_output = out_path + ".scrapling.html"
    args = [sys.executable, str(SCRIPT_DIR / "scrapling_extract.py"), kind, url, browser_output]
    if effective_path:
        args.extend(["--effective-url", effective_path])
    proxy = (os.getenv("SMART3W_PROXY_URL") or "").strip()
    if proxy:
        args.extend(["--proxy", proxy])
    args.extend(["--real-chrome", "--timeout-ms", str(max(1, int(timeout)) * 1000)])
    if kind == "stealthy":
        args.extend(["--headless", "--solve-cloudflare"])
    _raise_if_stopped(cancel_event, deadline)
    Path(out_path).unlink(missing_ok=True)
    Path(browser_output).unlink(missing_ok=True)
    if effective_path:
        Path(effective_path).unlink(missing_ok=True)
    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True
    proc: subprocess.Popen | None = None
    try:
        with tempfile.TemporaryFile() as stdout_handle, tempfile.TemporaryFile() as stderr_handle:
            try:
                proc = subprocess.Popen(
                    args, stdout=stdout_handle, stderr=stderr_handle, env=_browser_env(), **popen_kwargs
                )
            except OSError as exc:
                return 1, redact_secrets(f"无法启动浏览器抓取器: {exc}")
            if os.name == "nt":
                job_handle = _attach_windows_job(proc)
                if job_handle is not None:
                    try:
                        proc._smart3w_job_handle = job_handle  # type: ignore[attr-defined]
                    except Exception:  # noqa: BLE001
                        _terminate_windows_job(job_handle)
            else:
                try:
                    proc._smart3w_pgid = proc.pid  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001
                    pass
            wall_deadline = time.monotonic() + max(1, int(timeout)) + 30
            if deadline is not None:
                wall_deadline = min(wall_deadline, deadline)
            while True:
                rc = proc.poll()
                if rc is not None:
                    break
                if cancel_event is not None and cancel_event.is_set():
                    Path(out_path).unlink(missing_ok=True)
                    if effective_path:
                        Path(effective_path).unlink(missing_ok=True)
                    raise PipelineCancelled()
                if time.monotonic() >= wall_deadline:
                    Path(out_path).unlink(missing_ok=True)
                    if effective_path:
                        Path(effective_path).unlink(missing_ok=True)
                    if deadline is not None and time.monotonic() >= deadline:
                        raise PipelineTimeout("请求预算已耗尽，抓取已停止")
                    return 1, "浏览器抓取超时"
                time.sleep(0.05)
            stderr_handle.seek(0)
            detail = stderr_handle.read(65536).decode("utf-8", errors="replace").strip()
            stdout_handle.seek(0)
            if not detail:
                detail = stdout_handle.read(65536).decode("utf-8", errors="replace").strip()
            if int(rc) == 0:
                staged = Path(browser_output)
                try:
                    if staged.is_file() and staged.stat().st_size > 0:
                        os.replace(staged, out_path)
                    else:
                        return 1, redact_secrets(detail) or "浏览器未写出 HTML 内容"
                except OSError as exc:
                    return 1, redact_secrets(f"保存浏览器渲染结果失败: {exc}")
            return int(rc), redact_secrets(detail)
    finally:
        # 无论正常退出、非零退出、异常、取消还是超时，都回收整棵进程树（含孤儿孙进程）。
        if proc is not None:
            _terminate_process_tree(proc)
        Path(browser_output).unlink(missing_ok=True)


def _browser_effective_url(effective_path: str) -> str:
    try:
        return Path(effective_path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _verify_browser_effective(effective_path: str) -> None:
    effective = _browser_effective_url(effective_path)
    if not effective:
        return
    error = url_policy_error(effective)
    if error:
        raise PipelineError(f"最终 URL 被安全策略拒绝: {redact_secrets(error)}", "SSRF_BLOCKED")


def _check_browser_robots(
    url: str,
    robots_checker: object | None,
    *,
    cancel_event: threading.Event | None,
    deadline: float | None,
) -> None:
    """浏览器渲染前/最终 URL 复检 robots；robots_checker 为 None 表示未启用。"""
    if robots_checker is None:
        return
    _raise_if_stopped(cancel_event, deadline)
    is_cancelled = lambda: bool(cancel_event is not None and cancel_event.is_set())  # noqa: E731
    try:
        allowed = allows_with_budget(
            robots_checker,
            url,
            deadline=deadline,
            is_cancelled=is_cancelled,
        )
    except FetchWaitCancelled as exc:
        raise PipelineCancelled() from exc
    except TimeoutError as exc:
        raise PipelineTimeout("请求预算已耗尽，抓取已停止") from exc
    if not allowed:
        raise PipelineError("robots.txt 禁止抓取该 URL", "ROBOTS_BLOCKED")


def _browser_render(
    kind: str,
    url: str,
    out_path: str,
    effective_path: str,
    *,
    timeout: int,
    max_attempts: int,
    cancel_event: threading.Event | None,
    deadline: float | None,
    robots_checker: object | None = None,
) -> tuple[bool, str]:
    """返回 (成功, 错误/方法)。rc=2 视为安全拒绝，不重试。

    respect_robots 启用时（robots_checker 非 None），在启动浏览器子进程前先按
    robots 规则检查目标 URL；渲染完成后再对与目标不同的最终 URL 复检，拒绝时
    返回 ROBOTS_BLOCKED 且不运行浏览器。
    """
    _check_browser_robots(url, robots_checker, cancel_event=cancel_event, deadline=deadline)
    last_error = ""
    for attempt in range(1, max_attempts + 1):
        _raise_if_stopped(cancel_event, deadline)
        rc, detail = _browser_once(
            kind,
            url,
            out_path,
            effective_path,
            timeout=_attempt_timeout(timeout, deadline),
            cancel_event=cancel_event,
            deadline=deadline,
        )
        if rc == 2:
            Path(out_path).unlink(missing_ok=True)
            Path(effective_path).unlink(missing_ok=True)
            raise PipelineError(detail or "URL 被安全策略拒绝（浏览器抓取）", "SSRF_BLOCKED")
        if rc == 0 and Path(out_path).is_file() and Path(out_path).stat().st_size > 0:
            try:
                _verify_browser_effective(effective_path)
                if robots_checker is not None:
                    effective = _browser_effective_url(effective_path)
                    # 重定向/最终 URL 与原始目标不同时需再次遵守同一 robots 语义
                    if effective and effective != url:
                        _check_browser_robots(
                            effective,
                            robots_checker,
                            cancel_event=cancel_event,
                            deadline=deadline,
                        )
            except PipelineError:
                Path(out_path).unlink(missing_ok=True)
                Path(effective_path).unlink(missing_ok=True)
                raise
            return True, ""
        Path(out_path).unlink(missing_ok=True)
        if effective_path:
            Path(effective_path).unlink(missing_ok=True)
        last_error = detail or (f"浏览器返回空内容 (exit {rc})" if rc == 0 else f"浏览器抓取失败 (exit {rc})")
        if attempt < max_attempts:
            _sleep_backoff(attempt + 1, "", cancel_event, deadline, base_override_ms=1000)
    return False, redact_secrets(last_error)


def _try_browser_upgrade(
    url: str,
    out_path: str,
    effective_path: str,
    *,
    compress: bool,
    timeout: int,
    max_attempts: int,
    cancel_event: threading.Event | None,
    deadline: float | None,
    robots_checker: object | None = None,
) -> tuple[str | None, str]:
    """smart 降级：scrapling-http → stealthy；压缩模式下逐个做页面质量门控。"""
    failures: list[str] = []
    for kind, label in (("fetch", "scrapling-http"), ("stealthy", "scrapling-stealthy")):
        ok, detail = _browser_render(
            kind,
            url,
            out_path,
            effective_path,
            timeout=timeout,
            max_attempts=max_attempts,
            cancel_event=cancel_event,
            deadline=deadline,
            robots_checker=robots_checker,
        )
        if not ok:
            if detail:
                failures.append(detail)
            continue
        if compress:
            try:
                raw = Path(out_path).read_bytes()
                verdict = assess_page_quality(raw, "text/html")
            except Exception:  # noqa: BLE001 - 质量检查不可用沿用当前结果
                verdict = {"verdict": "ok"}
            if verdict.get("verdict") == "suspect":
                failures.append(f"{label} 渲染结果仍疑似 JS 外壳/反爬挑战页")
                continue
        return label, ""
    Path(out_path).unlink(missing_ok=True)
    Path(effective_path).unlink(missing_ok=True)
    return None, "; ".join(failures)


def _decode_page_html(raw: bytes) -> str:
    if raw.startswith(b"%PDF") or raw.startswith(b"PK"):
        return ""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    for encoding in ("utf-8-sig", "gb18030", "utf-16", "latin-1"):
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _write_page_meta(raw_path: str, url: str, content_type: str, meta_path: str) -> None:
    if not meta_path:
        return
    data: dict[str, str] = {}
    try:
        lower = content_type.lower()
        if not lower or any(token in lower for token in ("html", "xml", "text/plain")):
            raw = Path(raw_path).read_bytes()[:2_000_000]
            data = extract_page_metadata(_decode_page_html(raw), url)
    except Exception:  # noqa: BLE001 - 元数据失败不影响正文
        data = {}
    try:
        Path(meta_path).parent.mkdir(parents=True, exist_ok=True)
        Path(meta_path).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _maybe_document(raw_path: str, url: str, content_type: str) -> bool:
    base_type = content_type.split(";", 1)[0].strip().lower()
    if base_type in DOCUMENT_TYPES or base_type.startswith("application/vnd.openxmlformats-officedocument."):
        return True
    path_only = url.split("?", 1)[0].lower()
    if path_only.endswith(DOCUMENT_SUFFIXES):
        return True
    try:
        with open(raw_path, "rb") as handle:
            head = handle.read(4)
    except OSError:
        return False
    if head.startswith(b"%PDF"):
        return True
    if head.startswith(b"PK"):
        try:
            with zipfile.ZipFile(raw_path) as archive:
                names = set(archive.namelist())
            return "[Content_Types].xml" in names and any(name.startswith(("word/", "xl/", "ppt/")) for name in names)
        except (OSError, zipfile.BadZipFile, ValueError):
            return False
    return False


def _write_atomic_text(path: str, text: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _postprocess(
    url: str,
    out_path: str,
    meta_path: str,
    content_type: str,
    *,
    compress: bool,
    log: list[str],
) -> None:
    _write_page_meta(out_path, url, content_type, meta_path)
    if _maybe_document(out_path, url, content_type):
        try:
            parsed = extract_document_file(out_path, content_type, url)
        except NotADocument:
            parsed = None
        except DocumentError as exc:
            raise PipelineError(f"文档解析失败: {exc}") from exc
        except Exception as exc:  # noqa: BLE001 - 解析器异常不得穿透 MCP 工具边界
            raise PipelineError(f"文档解析失败: {type(exc).__name__}") from exc
        if parsed is not None:
            markdown = parsed.get("markdown") or ""
            _write_atomic_text(out_path, markdown)
            summary = {key: value for key, value in parsed.items() if key != "markdown"}
            summary["chars"] = len(markdown)
            log.append("__SMART3W_DOCUMENT__ " + json.dumps(summary, ensure_ascii=False))
            return
    lower_type = content_type.lower()
    if not compress:
        return
    if lower_type.startswith("text/markdown"):
        log.append("检测到 text/markdown，跳过 HTML 压缩")
        return
    from smart3w_core import compress_html, compress_wechat

    compressed_path = out_path + ".compressed.part"
    Path(compressed_path).unlink(missing_ok=True)
    try:
        ok = False
        if "mp.weixin.qq.com" in url:
            ok = compress_wechat(out_path, compressed_path)
        if not ok:
            ok = compress_html(out_path, compressed_path)
        if ok and Path(compressed_path).is_file() and Path(compressed_path).stat().st_size > 0:
            os.replace(compressed_path, out_path)
    except Exception as exc:  # noqa: BLE001 - 压缩失败回退原始内容
        log.append(f"压缩失败，保留原始内容: {redact_secrets(str(exc))}")
    finally:
        Path(compressed_path).unlink(missing_ok=True)


def fetch_to_file(
    url: str,
    mode: str,
    out_path: str,
    *,
    compress: bool,
    timeout: int,
    max_attempts: int = 2,
    respect_robots: bool = False,
    accept_html: bool = False,
    conditional: dict[str, str] | None = None,
    effective_path: str = "",
    meta_path: str = "",
    http_meta_path: str = "",
    cancel_event: threading.Event | None = None,
    deadline: float | None = None,
    robots_checker: object | None = None,
) -> dict[str, Any]:
    """执行抓取后的全部后处理，返回 {success, method, log, not_modified?}。

    输出文件写入 out_path；失败抛 PipelineError（含 error_code）。
    """
    if mode not in ("get", "fetch", "stealthy", "smart"):
        raise PipelineError(f"未知抓取模式: {mode}")
    _raise_if_stopped(cancel_event, deadline)
    conditional = conditional or {}
    checker = robots_checker if respect_robots else None
    method: str | None = None
    content_type = ""
    log: list[str] = []
    failures: list[str] = []
    not_modified = False

    if mode in ("get", "smart"):
        if mode == "get":
            engines = ("python", "curl")
        else:
            engines = ("python", "curl")
        for engine_name in engines:
            status, used_method, detail = _http_via(
                engine_name,
                url,
                out_path,
                effective_path,
                http_meta_path,
                timeout=timeout,
                max_attempts=max_attempts,
                accept_html=accept_html,
                conditional=conditional,
                cancel_event=cancel_event,
                deadline=deadline,
                robots_checker=checker,
            )
            if status == "ok":
                method = used_method
                content_type = detail
                break
            if status == "not_modified":
                method = used_method
                not_modified = True
                break
            if status == "failed" and detail:
                failures.append(f"{used_method}: {detail}")
            if status == "unavailable" and detail:
                failures.append(detail)
        if method is None and mode == "get":
            _raise_if_stopped(cancel_event, deadline)
            raise PipelineError("抓取失败: " + ("; ".join(failures) or "所有 HTTP 策略均失败"))

    if mode == "smart" and not not_modified:
        if method is not None:
            if compress:
                try:
                    verdict = assess_page_quality(Path(out_path).read_bytes(), content_type)
                except Exception:  # noqa: BLE001
                    verdict = {"verdict": "ok"}
                if verdict.get("verdict") == "suspect":
                    backup = Path(out_path).read_bytes()
                    backup_effective = (
                        Path(effective_path).read_text(encoding="utf-8", errors="replace")
                        if effective_path and Path(effective_path).is_file()
                        else None
                    )
                    original_method, original_type = method, content_type
                    browser_method, browser_error = _try_browser_upgrade(
                        url,
                        out_path,
                        effective_path,
                        compress=True,
                        timeout=timeout,
                        max_attempts=max_attempts,
                        cancel_event=cancel_event,
                        deadline=deadline,
                        robots_checker=checker,
                    )
                    if browser_method:
                        method, content_type = browser_method, "text/html"
                        log.append(f"页面质量门控已通过浏览器渲染升级: {method}")
                    else:
                        Path(out_path).write_bytes(backup)
                        if backup_effective is not None and effective_path:
                            Path(effective_path).write_text(backup_effective, encoding="utf-8")
                        method, content_type = original_method, original_type
                        log.append(f"浏览器未得到更高质量的页面，保留原 {method} 结果: {redact_secrets(browser_error)}")
        else:
            browser_method, browser_error = _try_browser_upgrade(
                url,
                out_path,
                effective_path,
                compress=compress,
                timeout=timeout,
                max_attempts=max_attempts,
                cancel_event=cancel_event,
                deadline=deadline,
                robots_checker=checker,
            )
            if browser_method:
                method, content_type = browser_method, "text/html"
            else:
                _raise_if_stopped(cancel_event, deadline)
                details = [
                    detail for detail in ("HTTP: " + "; ".join(failures) if failures else "", browser_error) if detail
                ]
                raise PipelineError("smart 模式所有策略均失败" + (": " + "; ".join(details) if details else ""))

    if mode == "fetch":
        ok, detail = _browser_render(
            "fetch",
            url,
            out_path,
            effective_path,
            timeout=timeout,
            max_attempts=max_attempts,
            cancel_event=cancel_event,
            deadline=deadline,
            robots_checker=checker,
        )
        if not ok:
            _raise_if_stopped(cancel_event, deadline)
            raise PipelineError("fetch 模式抓取失败" + (f": {detail}" if detail else ""))
        method, content_type = "scrapling-http", "text/html"
    elif mode == "stealthy":
        ok, detail = _browser_render(
            "stealthy",
            url,
            out_path,
            effective_path,
            timeout=timeout,
            max_attempts=max_attempts,
            cancel_event=cancel_event,
            deadline=deadline,
            robots_checker=checker,
        )
        if not ok:
            _raise_if_stopped(cancel_event, deadline)
            raise PipelineError("stealthy 模式抓取失败" + (f": {detail}" if detail else ""))
        method, content_type = "scrapling-stealthy", "text/html"

    assert method is not None
    if not not_modified:
        _postprocess(url, out_path, meta_path, content_type, compress=compress, log=log)
    log.append(f"方法: {method}")
    return {
        "success": True,
        "method": method,
        "log": "\n".join(line for line in log if line),
        "not_modified": not_modified,
    }
