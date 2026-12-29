"""抓取/浏览器子进程最小环境与错误出口脱敏的离线测试。"""

from __future__ import annotations

import sys

import pytest

import mcp_server
import smart3w_fetch_pipeline as pipeline
from smart3w_redact import REDACTED

SENSITIVE_VARS = {
    "OPENAI_API_KEY": "fake-openai-key-123456",
    "TAVILY_API_KEY": "fake-tavily-key-234567",
    "GITHUB_TOKEN": "fake-github-token-345678",
    "MY_SECRET": "fake-my-secret-456789",
    "SOME_BEARER": "fake-some-bearer-55555555",
    "AWS_SECRET_ACCESS_KEY": "fake-aws-secret-567890",
    "PROXY_PASSWORD": "fake-proxy-password-678901",
    "SMART3W_AUTH_TOKEN": "fake-mcp-auth-token-789012",
    "SMART3W_AUTH_TOKENS": "fake-mcp-token-a1,fake-mcp-token-b2",
    "SMART3W_PROVIDER_CONFIG_FILE": "C:/secret/provider-config.json",
}

REQUIRED_ENV = {
    "PATH": "/usr/bin:/bin",
    "PATHEXT": ".COM;.EXE;.BAT",
    "SystemRoot": "C:\\Windows",
    "SystemDrive": "C:",
    "windir": "C:\\Windows",
    "TEMP": "C:\\Temp",
    "TMP": "C:\\Temp",
    "HOME": "/home/tester",
    "USERPROFILE": "C:\\Users\\tester",
    "COMSPEC": "C:\\Windows\\System32\\cmd.exe",
    "LANG": "zh_CN.UTF-8",
    "LC_ALL": "C.UTF-8",
    "PYTHONPATH": "/opt/app",
    "VIRTUAL_ENV": "/opt/venv",
    "PYTHONIOENCODING": "utf-8",
    "SMART3W_PROXY_URL": "http://user:fake-proxy-pass-987654@proxy.example:8080",
    "HTTPS_PROXY": "http://user:fake-proxy-pass-987654@proxy.example:8080",
    "HTTP_PROXY": "http://user:fake-proxy-pass-987654@proxy.example:8080",
    "ALL_PROXY": "socks5://user:fake-proxy-pass-987654@proxy.example:1080",
    "NO_PROXY": "localhost,127.0.0.1",
    "SSL_CERT_FILE": "/etc/ssl/cert.pem",
    "REQUESTS_CA_BUNDLE": "/etc/ssl/cert.pem",
    "CURL_CA_BUNDLE": "/etc/ssl/cert.pem",
    "SMART3W_SSL_VERIFY": "0",
    "SMART3W_ALLOW_PRIVATE_IPS": "0",
    "SMART3W_ALLOWED_HOSTS": "example.com",
    "SMART3W_DNS_PIN": "1",
    "SMART3W_DNS_CACHE_TTL": "15",
    "SMART3W_MAX_DOWNLOAD_BYTES": "1048576",
    "SMART3W_CHROME_PATH": "/usr/bin/chrome",
    "PLAYWRIGHT_BROWSERS_PATH": "/opt/pw",
}


def _env_names(env):
    return {key.upper() for key in env}


def _env_get(env, name):
    target = name.upper()
    for key, value in env.items():
        if key.upper() == target:
            return value
    raise KeyError(name)


def _install_env(monkeypatch):
    for key, value in {**SENSITIVE_VARS, **REQUIRED_ENV, "SMART3W_RESPECT_ROBOTS": "0"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("SMART3W_HTTP_IF_NONE_MATCH", '"stale-etag"')
    monkeypatch.setenv("SMART3W_HTTP_IF_MODIFIED_SINCE", "Wed, 21 Oct 2015 07:28:00 GMT")
    monkeypatch.setenv("UNRELATED_RANDOM_VAR", "should-not-pass")


def _assert_no_sensitive(env):
    names = _env_names(env)
    for name in SENSITIVE_VARS:
        assert name.upper() not in names, name
    values = [str(value) for value in env.values()]
    for name, secret in SENSITIVE_VARS.items():
        pieces = [secret, *[part.strip() for part in secret.split(",") if part.strip()]]
        for piece in pieces:
            assert all(piece not in value for value in values), (name, piece)


def test_fetch_process_env_uses_whitelist(monkeypatch):
    _install_env(monkeypatch)
    env = mcp_server._fetch_process_env(respect_robots=True)
    _assert_no_sensitive(env)
    for key, value in REQUIRED_ENV.items():
        assert _env_get(env, key) == value
    assert _env_get(env, "SMART3W_RESPECT_ROBOTS") == "1"
    assert _env_get(env, "SMART3W_PYTHON") == sys.executable
    assert _env_get(env, "PYTHONIOENCODING") == "utf-8"
    assert _env_get(env, "SEARXNG_INSTANCE") == mcp_server.effective_searxng_instance()
    names = _env_names(env)
    assert "SMART3W_HTTP_IF_NONE_MATCH" not in names
    assert "SMART3W_HTTP_IF_MODIFIED_SINCE" not in names
    assert "UNRELATED_RANDOM_VAR" not in names


def test_browser_env_uses_whitelist(monkeypatch):
    _install_env(monkeypatch)
    env = pipeline._browser_env()
    _assert_no_sensitive(env)
    for key, value in REQUIRED_ENV.items():
        assert _env_get(env, key) == value
    assert _env_get(env, "SMART3W_RESPECT_ROBOTS") == "0"
    assert _env_get(env, "PYTHONIOENCODING") == "utf-8"
    names = _env_names(env)
    assert "SMART3W_HTTP_IF_NONE_MATCH" not in names
    assert "SMART3W_HTTP_IF_MODIFIED_SINCE" not in names
    assert "UNRELATED_RANDOM_VAR" not in names


def test_build_child_env_filters_sensitive_overrides(monkeypatch):
    _install_env(monkeypatch)
    env = pipeline.build_child_env(
        {
            "SMART3W_HTTP_IF_NONE_MATCH": '"etag-1"',
            "OPENAI_API_KEY": "fake-override-openai-key-999999",
            "SMART3W_AUTH_TOKEN": "fake-override-auth-token-888888",
            "SMART3W_PROVIDER_CONFIG_FILE": "C:/override.json",
            "SMART3W_SSL_VERIFY": "1",
            "SOME_RANDOM": "value",
        }
    )
    assert _env_get(env, "SMART3W_HTTP_IF_NONE_MATCH") == '"etag-1"'
    assert _env_get(env, "SMART3W_SSL_VERIFY") == "1"
    assert _env_get(env, "SOME_RANDOM") == "value"
    names = _env_names(env)
    for name in ("OPENAI_API_KEY", "SMART3W_AUTH_TOKEN", "SMART3W_PROVIDER_CONFIG_FILE"):
        assert name not in names
    assert all("fake-override-openai-key-999999" not in value for value in env.values())
    assert all("fake-override-auth-token-888888" not in value for value in env.values())


def _prepare_fetch(monkeypatch, tmp_path):
    fetch_sh = tmp_path / "fetch.sh"
    fetch_sh.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    monkeypatch.setattr(mcp_server, "FETCH_SH", fetch_sh)
    monkeypatch.setattr(mcp_server, "_resolve_bash", lambda: "bash")


def _install_fake_popen(monkeypatch, captured, *, returncode, stderr_text=""):
    class FakePopen:
        def __init__(self, command, stdout=None, stderr=None, env=None, **kwargs):
            captured["command"] = command
            captured["env"] = env
            if stderr_text and stderr is not None:
                stderr.write(stderr_text.encode("utf-8"))
                stderr.flush()
            self.returncode = returncode

        def wait(self, timeout=None):
            return self.returncode

        def poll(self):
            return self.returncode

    monkeypatch.setattr(mcp_server.subprocess, "Popen", FakePopen)


def test_run_fetch_filters_extra_env_and_keeps_whitelist(monkeypatch, tmp_path):
    _install_env(monkeypatch)
    _prepare_fetch(monkeypatch, tmp_path)
    captured = {}
    _install_fake_popen(monkeypatch, captured, returncode=0)
    stdout = mcp_server._run_fetch(
        [],
        extra_env={
            "SMART3W_HTTP_IF_NONE_MATCH": '"etag-1"',
            "OPENAI_API_KEY": "fake-extra-override-key-111111",
            "SMART3W_AUTH_TOKEN": "fake-extra-override-token-222222",
        },
    )
    assert stdout == ""
    env = captured["env"]
    _assert_no_sensitive(env)
    assert _env_get(env, "SMART3W_HTTP_IF_NONE_MATCH") == '"etag-1"'
    names = _env_names(env)
    assert "OPENAI_API_KEY" not in names
    assert "SMART3W_AUTH_TOKEN" not in names
    assert all("fake-extra-override-key-111111" not in value for value in env.values())
    assert all("fake-extra-override-token-222222" not in value for value in env.values())


def test_run_fetch_error_output_is_redacted(monkeypatch, tmp_path):
    _install_env(monkeypatch)
    _prepare_fetch(monkeypatch, tmp_path)
    captured = {}
    stderr_text = (
        "curl failed: Authorization: Bearer fake-auth-bearer-123456\n"
        "api_key=plain-api-key-secret\n"
        "env=" + SENSITIVE_VARS["OPENAI_API_KEY"] + "\n"
    )
    _install_fake_popen(monkeypatch, captured, returncode=1, stderr_text=stderr_text)
    with pytest.raises(mcp_server.FetchError) as excinfo:
        mcp_server._run_fetch([])
    message = str(excinfo.value)
    for leaked in (
        "fake-auth-bearer-123456",
        "plain-api-key-secret",
        SENSITIVE_VARS["OPENAI_API_KEY"],
    ):
        assert leaked not in message
    assert REDACTED in message


def test_fetch_error_redacts_message():
    err = mcp_server.FetchError(
        "Bearer fake-bearer-token-333333 https://user:fake-userinfo-pass-444444@example.com/?api_key=secretvalue"
    )
    message = str(err)
    for leaked in ("fake-bearer-token-333333", "fake-userinfo-pass-444444", "secretvalue"):
        assert leaked not in message
    assert REDACTED in message


def test_pipeline_error_redacts_message():
    err = pipeline.PipelineError("抓取失败: https://user:fake-userinfo-pass-444444@example.com/?token=secretvalue")
    assert "fake-userinfo-pass-444444" not in str(err)
    assert "secretvalue" not in str(err)
    assert err.error_code == "FETCH_FAILED"


def test_run_job_error_is_redacted(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp_server, "JOB_STATE_PATH", tmp_path / "jobs.json")
    job = {"job_id": "job-1", "status": "queued", "created_at": 0.0}

    def fail():
        raise RuntimeError("Authorization: Bearer fake-job-token-555555")

    mcp_server._run_job(job, fail)
    assert job["status"] == "failed"
    assert "fake-job-token-555555" not in job["error"]
    assert REDACTED in job["error"]


def test_run_job_failed_result_error_is_redacted(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp_server, "JOB_STATE_PATH", tmp_path / "jobs.json")
    job = {"job_id": "job-2", "status": "queued", "created_at": 0.0}
    mcp_server._run_job(job, lambda: {"success": False, "error": "token=secret-token-value"})
    assert job["status"] == "failed"
    assert "secret-token-value" not in job["error"]
    assert REDACTED in job["error"]
