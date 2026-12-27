"""集中脱敏工具：已知 secret 精确替换 + 常见敏感形态正则替换。

本模块只返回脱敏后的字符串，不记录、不打印任何明文凭据。
供 fetch 主链错误/日志出口、浏览器/抓取子进程错误以及离线基准复用。
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping

REDACTED = "[REDACTED]"

# 环境变量名中像凭据的片段；同时覆盖 SMART3W_AUTH_TOKEN(S)、*_API_KEY、*_SECRET 等。
_ENV_SECRET_NAME_RE = re.compile(r"(?i)(?:_API_?KEY|TOKEN|SECRET|BEARER)")
MIN_ENV_SECRET_LENGTH = 8
MIN_EXTRA_SECRET_LENGTH = 4

# URL 中的 userinfo（如 http://user:password@host、socks5://user@host 等）。
_URL_USERINFO_RE = re.compile(r"(?i)(\b[a-z][a-z0-9+.\-]*://)[^/\s@?#]+@")

# Authorization / Proxy-Authorization 请求头。
_AUTH_HEADER_RE = re.compile(
    r"(?i)(\b(?:authorization|proxy-authorization)[\"']?\s*[:=]\s*)"
    r"(?:[\"']?(?:bearer\s+|basic\s+)?)[^\"'\s;,}]+"
)

# Bearer 令牌（出现在非标准头位置时也覆盖）。
_BEARER_RE = re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=-]{6,}")

# Cookie / Set-Cookie 整行。
_COOKIE_RE = re.compile(r"(?i)(\b(?:set-cookie|cookie)\s*[:=]\s*)[^\r\n]+")

# 键值形态：api_key=... / token: ... / JSON "secret_key": "..." 等。
_KV_NAMES = (
    r"api[_-]?key|apikey|x-api-key|access[_-]?token|refresh[_-]?token|"
    r"auth[_-]?token|id[_-]?token|client[_-]?secret|secret[_-]?key|secret|"
    r"token|password|passwd|pwd|session(?:id)?|bearer|signature"
)
_KEY_VALUE_RE = re.compile(
    rf"(?i)(\b(?:{_KV_NAMES})[\"']?\s*[:=]\s*)"
    r"(?:\"[^\"]*\"|\'[^\']*\'|[^\s\"\'&;,}]+)"
)

# URL query 中的敏感参数（仅替换参数值，避免误伤普通查询参数）。
_URL_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:key|api[_-]?key|apikey|x-api-key|token|access[_-]?token|"
    r"refresh[_-]?token|auth[_-]?token|secret(?:[_-]?key)?|password|passwd|pwd|"
    r"session(?:id)?|signature|sig|client[_-]?secret)=)"
    r"([^&#\s\"'<>]+)"
)

# 常见 API key 形态：sk-/pk-/ak-、tvly-、fc- 等。
_KEY_SHAPE_RE = re.compile(
    r"\b(?:sk|pk|ak|tvly|fc|exa|anysearch|brave|ds)[-_][A-Za-z0-9_-]{8,}\b"
)


def environment_secrets(environ: Mapping[str, str] | None = None) -> list[str]:
    """返回当前环境中名称像凭据且长度足够的 secret 值（长值优先）。"""
    source = os.environ if environ is None else environ
    found: set[str] = set()
    for name, value in source.items():
        if not isinstance(name, str) or not isinstance(value, str):
            continue
        if not _ENV_SECRET_NAME_RE.search(name):
            continue
        candidate = value.strip()
        if len(candidate) >= MIN_ENV_SECRET_LENGTH:
            found.add(candidate)
        # 多令牌环境变量（如 SMART3W_AUTH_TOKENS="a,b"）按逗号拆分，逐项精确替换。
        if "," in candidate:
            for part in candidate.split(","):
                token = part.strip()
                if len(token) >= MIN_ENV_SECRET_LENGTH:
                    found.add(token)
    return sorted(found, key=len, reverse=True)


def _exact_secrets(extra_secrets: Iterable[str] | None) -> list[str]:
    secrets: set[str] = set(environment_secrets())
    if extra_secrets:
        for item in extra_secrets:
            if not isinstance(item, str):
                continue
            candidate = item.strip()
            if len(candidate) >= MIN_EXTRA_SECRET_LENGTH:
                secrets.add(candidate)
    return sorted(secrets, key=len, reverse=True)


def redact_secrets(text: str, extra_secrets: Iterable[str] | None = None) -> str:
    """对文本做精确 secret 替换 + 常见敏感形态正则脱敏。"""
    cleaned = text if isinstance(text, str) else str(text)
    # 1) 已知 secret 精确替换（长值优先，避免部分替换留下残片）。
    for secret in _exact_secrets(extra_secrets):
        if secret and secret in cleaned:
            cleaned = cleaned.replace(secret, REDACTED)
    # 2) 常见敏感形态。
    cleaned = _URL_USERINFO_RE.sub(r"\1" + REDACTED + "@", cleaned)
    cleaned = _AUTH_HEADER_RE.sub(r"\1" + REDACTED, cleaned)
    cleaned = _BEARER_RE.sub(r"\1" + REDACTED, cleaned)
    cleaned = _COOKIE_RE.sub(r"\1" + REDACTED, cleaned)
    cleaned = _KEY_VALUE_RE.sub(r"\1" + REDACTED, cleaned)
    cleaned = _URL_QUERY_SECRET_RE.sub(r"\1" + REDACTED, cleaned)
    cleaned = _KEY_SHAPE_RE.sub(REDACTED, cleaned)
    return cleaned


def redact_proxy_url(url: str) -> str:
    """脱敏代理 URL：隐藏 userinfo 凭据并清理 query 中的敏感参数。"""
    if url is None:
        return ""
    cleaned = url if isinstance(url, str) else str(url)
    if not cleaned:
        return ""
    return redact_secrets(cleaned)


def sanitize_error(value: object, limit: int = 280) -> str:
    """脱敏、压平空白并截断错误文本；空值返回空串。"""
    if not value:
        return ""
    cleaned = redact_secrets(str(value))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if limit is not None and limit > 0 and len(cleaned) > limit:
        return cleaned[: max(0, limit - 1)].rstrip() + "…"
    return cleaned


__all__ = [
    "MIN_ENV_SECRET_LENGTH",
    "REDACTED",
    "environment_secrets",
    "redact_proxy_url",
    "redact_secrets",
    "sanitize_error",
]
