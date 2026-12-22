"""Docker 镜像默认值：WebUI 配置应默认保存在 /data/jobs 持久化目录。"""

from __future__ import annotations

import shlex
from pathlib import Path

import smart3w_provider_config as cfg

ROOT = Path(__file__).resolve().parents[1]


def _dockerfile_instructions() -> list[str]:
    instructions: list[str] = []
    logical = ""
    for raw in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not logical and (not line or line.startswith("#")):
            continue
        if line.endswith("\\"):
            logical += line[:-1].strip() + " "
            continue
        instructions.append((logical + line).strip())
        logical = ""
    if logical:
        instructions.append(logical.strip())
    return instructions


def _image_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for instruction in _dockerfile_instructions():
        if not instruction.upper().startswith("ENV "):
            continue
        for token in shlex.split(instruction[4:]):
            key, sep, value = token.partition("=")
            if sep:
                env[key] = value
    return env


def test_image_defaults_webui_config_to_persistent_jobs_directory(monkeypatch):
    env = _image_env()
    assert env["HOME"] == "/home/smart3w"
    assert env["SMART3W_PROVIDER_CONFIG_FILE"] == "/data/jobs/provider_config.json"
    for name in ("SMART3W_JOB_STATE", "SMART3W_HOME", "SMART3W_PROVIDER_CONFIG_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", env["SMART3W_PROVIDER_CONFIG_FILE"])
    assert cfg.provider_config_path() == Path("/data/jobs/provider_config.json")
    instructions = _dockerfile_instructions()
    assert any("mkdir -p /data/profiles /data/jobs" in line for line in instructions)
    assert any("chown -R smart3w:smart3w /app /data/profiles /data/jobs" in line for line in instructions)


def test_compose_override_remains_available(tmp_path, monkeypatch):
    custom = tmp_path / "provider_config.json"
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(custom))
    assert cfg.provider_config_path() == custom


def test_compose_relies_on_image_default_config_path():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "SMART3W_PROVIDER_CONFIG_FILE:" not in compose
    assert "- ./smart3w_data:/data/jobs" in compose


def _compose_environment_keys() -> list[str]:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8").splitlines()
    keys: list[str] = []
    in_environment = False
    for line in compose:
        if line == "    environment:":
            in_environment = True
            continue
        if not in_environment:
            continue
        if line and not line.startswith("      "):
            break
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        key, sep, _ = value.partition(":")
        assert sep == ":", f"unexpected Compose env line: {value}"
        keys.append(key.strip())
    return keys


def test_compose_only_passes_infrastructure_environment():
    # 搜索 API 密钥、实例地址、路由策略等全部由 /ui/ 保存到持久化配置。
    assert _compose_environment_keys() == [
        "SMART3W_AUTH_TOKEN",
        "SMART3W_HOST",
        "SMART3W_PORT",
        "SMART3W_PROXY_URL",
    ]
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "SEARXNG_INSTANCE" not in compose
    assert "_API_KEY" not in compose and "SEARCH_PROVIDER" not in compose
    assert "SMART3W_PROVIDER_CONFIG_FILE" not in compose


def test_image_defines_persistent_runtime_paths_without_search_env():
    env = _image_env()
    assert env["SMART3W_JOB_STATE"] == "/data/jobs/jobs.json"
    assert env["SMART3W_PROVIDER_HEALTH_FILE"] == "/data/jobs/provider_health.json"
    assert env["SMART3W_PROFILE_DIR"] == "/data/profiles"
    assert env["SMART3W_CHROME"] == "/opt/google/chrome/chrome"
    assert env["SMART3W_CHROME_PATH"] == "/opt/google/chrome/chrome"
    assert "SEARXNG_INSTANCE" not in env
    assert not any(name.startswith("SMART3W_SEARCH_") or name.endswith("_API_KEY") for name in env)
