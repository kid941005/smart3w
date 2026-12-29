"""resolve_target_ips 的 TTL 缓存、single-flight 与策略复检。"""

import socket
import threading
import time
from types import SimpleNamespace

import pytest

import smart3w_url_utils as url_utils


def _addr(ip: str):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return (family, socket.SOCK_STREAM, 6, "", (ip, 0))


def _run_threads(targets):
    results: list[object] = [None] * len(targets)
    errors: list[BaseException | None] = [None] * len(targets)

    def runner(index, fn):
        try:
            results[index] = fn()
        except BaseException as exc:  # noqa: BLE001 - 测试收集线程异常
            errors[index] = exc

    threads = [threading.Thread(target=runner, args=(i, fn), daemon=True) for i, fn in enumerate(targets)]
    for thread in threads:
        thread.start()
    return threads, results, errors


def _join(threads):
    for thread in threads:
        thread.join(3.0)
    assert not any(thread.is_alive() for thread in threads)


def _wait_for_waiters(count: int):
    with url_utils._DNS_COND:
        ok = url_utils._DNS_COND.wait_for(
            lambda: len(url_utils._DNS_INFLIGHT) == 1 and next(iter(url_utils._DNS_INFLIGHT.values())).waiters == count,
            timeout=2.0,
        )
    assert ok


@pytest.fixture(autouse=True)
def _isolate_dns(monkeypatch):
    url_utils.clear_dns_cache()
    for name in (
        "SMART3W_DNS_CACHE_TTL",
        "SMART3W_DNS_TIMEOUT",
        "SMART3W_ALLOW_PRIVATE_IPS",
        "SMART3W_ALLOWED_HOSTS",
        "SMART3W_ALLOW_UNRESOLVED",
        "SMART3W_TRUST_PROXY_DNS",
        "SMART3W_PROXY_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    yield
    url_utils.clear_dns_cache()


def _fake_clock(monkeypatch, start: float = 1000.0):
    clock = [start]
    monkeypatch.setattr(url_utils, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    return clock


def test_cache_hit_returns_copy_preserves_order_and_dedupes(monkeypatch):
    calls = []

    def fake(host, port):
        calls.append(host)
        return [_addr("203.0.113.7"), _addr("2001:db8::7"), _addr("203.0.113.7")]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    first = url_utils.resolve_target_ips("order.example")
    assert first == ["203.0.113.7", "2001:db8::7"]
    first.append("mutated")
    second = url_utils.resolve_target_ips("ORDER.EXAMPLE.")
    assert second == ["203.0.113.7", "2001:db8::7"]
    assert calls == ["order.example"]


def test_normalize_dns_host_variants():
    assert url_utils._normalize_dns_host("Example.COM") == "example.com"
    assert url_utils._normalize_dns_host("  example.com.  ") == "example.com"
    assert url_utils._normalize_dns_host("example.com:443") == "example.com"
    assert url_utils._normalize_dns_host("[2001:DB8::1]:443") == "2001:db8::1"
    assert url_utils._normalize_dns_host("2001:DB8:0:0:0:0:0:1") == "2001:db8::1"
    assert url_utils._normalize_dns_host("fe80::1%ETH0") == "fe80::1%eth0"
    assert url_utils._normalize_dns_host("") == ""
    assert url_utils._normalize_dns_host("   ") == ""
    assert url_utils._normalize_dns_host("[::1") == ""


def test_ip_port_and_case_host_keys_share_cache_entry(monkeypatch):
    calls = []

    def fake(host, port):
        calls.append(host)
        return [_addr("198.51.100.40")]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert url_utils.resolve_target_ips("2001:DB8::1") == ["198.51.100.40"]
    assert url_utils.resolve_target_ips("[2001:db8::1]:443") == ["198.51.100.40"]
    assert url_utils.resolve_target_ips("2001:db8:0:0:0:0:0:1") == ["198.51.100.40"]
    assert calls == ["2001:db8::1"]
    assert url_utils.resolve_target_ips("Example.COM") == ["198.51.100.40"]
    assert url_utils.resolve_target_ips("example.com:443") == ["198.51.100.40"]
    assert url_utils.resolve_target_ips("EXAMPLE.com.") == ["198.51.100.40"]
    assert calls == ["2001:db8::1", "example.com"]


def test_blank_host_returns_empty_without_lookup(monkeypatch):
    calls = []

    def fake(host, port):
        calls.append(host)
        return []

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert url_utils.resolve_target_ips("") == []
    assert url_utils.resolve_target_ips("   ") == []
    assert calls == []


def test_default_ttl_is_30_seconds_and_expires(monkeypatch):
    clock = _fake_clock(monkeypatch)
    calls = []

    def fake(host, port):
        calls.append(host)
        return [_addr(f"203.0.113.{len(calls)}")]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert url_utils.resolve_target_ips("ttl.example") == ["203.0.113.1"]
    clock[0] += 29.9
    assert url_utils.resolve_target_ips("ttl.example") == ["203.0.113.1"]
    assert calls == ["ttl.example"]
    clock[0] += 0.2
    assert url_utils.resolve_target_ips("ttl.example") == ["203.0.113.2"]
    assert calls == ["ttl.example", "ttl.example"]


def test_ttl_env_controls_expiry(monkeypatch):
    monkeypatch.setenv("SMART3W_DNS_CACHE_TTL", "5")
    clock = _fake_clock(monkeypatch)
    calls = []

    def fake(host, port):
        calls.append(host)
        return [_addr(f"198.51.100.{len(calls)}")]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert url_utils.resolve_target_ips("five.example") == ["198.51.100.1"]
    clock[0] += 4.9
    assert url_utils.resolve_target_ips("five.example") == ["198.51.100.1"]
    assert calls == ["five.example"]
    clock[0] += 0.2
    assert url_utils.resolve_target_ips("five.example") == ["198.51.100.2"]
    assert calls == ["five.example", "five.example"]


def test_dns_cache_ttl_env_parsing(monkeypatch):
    monkeypatch.delenv("SMART3W_DNS_CACHE_TTL", raising=False)
    assert url_utils._dns_cache_ttl() == 30.0
    for bad in ("", "abc", "-1", "-0.5", "nan", "inf", "-inf"):
        monkeypatch.setenv("SMART3W_DNS_CACHE_TTL", bad)
        assert url_utils._dns_cache_ttl() == 30.0
    monkeypatch.setenv("SMART3W_DNS_CACHE_TTL", "12.5")
    assert url_utils._dns_cache_ttl() == 12.5
    monkeypatch.setenv("SMART3W_DNS_CACHE_TTL", "0")
    assert url_utils._dns_cache_ttl() == 0.0


def test_ttl_zero_disables_cache(monkeypatch):
    monkeypatch.setenv("SMART3W_DNS_CACHE_TTL", "0")
    calls = []

    def fake(host, port):
        calls.append(host)
        return [_addr(f"198.51.100.{len(calls)}")]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert url_utils.resolve_target_ips("nocache.example") == ["198.51.100.1"]
    assert url_utils.resolve_target_ips("nocache.example") == ["198.51.100.2"]
    assert len(calls) == 2
    monkeypatch.delenv("SMART3W_DNS_CACHE_TTL")
    assert url_utils.resolve_target_ips("nocache.example") == ["198.51.100.3"]
    assert url_utils.resolve_target_ips("nocache.example") == ["198.51.100.3"]
    assert len(calls) == 3


def test_failure_not_cached_and_retry_succeeds(monkeypatch):
    attempts = []

    def fake(host, port):
        attempts.append(host)
        if len(attempts) == 1:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [_addr("198.51.100.10")]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert url_utils.resolve_target_ips("retry.example") == []
    assert url_utils.resolve_target_ips("retry.example") == ["198.51.100.10"]
    assert attempts == ["retry.example", "retry.example"]


def test_empty_result_not_cached_and_retry_succeeds(monkeypatch):
    attempts = []

    def fake(host, port):
        attempts.append(host)
        if len(attempts) == 1:
            return []
        return [_addr("198.51.100.11")]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert url_utils.resolve_target_ips("empty.example") == []
    assert url_utils.resolve_target_ips("empty.example") == ["198.51.100.11"]
    assert attempts == ["empty.example", "empty.example"]


def test_singleflight_concurrent_same_host_runs_getaddrinfo_once(monkeypatch):
    gate = threading.Event()
    calls = []

    def fake(host, port):
        calls.append(host)
        gate.wait(5.0)
        return [_addr("93.184.216.34"), _addr("93.184.216.34"), _addr("2606:2800:220:1:248:1893:25c8:1946")]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    targets = [
        lambda: url_utils.resolve_target_ips("Example.COM"),
        lambda: url_utils.resolve_target_ips("example.com."),
        lambda: url_utils.resolve_target_ips("example.com:443"),
        lambda: url_utils.resolve_target_ips("  EXAMPLE.com. "),
    ]
    threads, results, errors = _run_threads(targets)
    _wait_for_waiters(3)
    assert len(calls) == 1
    gate.set()
    _join(threads)
    assert errors == [None, None, None, None]
    expected = ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]
    assert results == [expected, expected, expected, expected]
    assert calls == ["example.com"]
    assert url_utils.resolve_target_ips("example.com") == expected
    assert calls == ["example.com"]


def test_singleflight_failure_shared_then_retry_succeeds(monkeypatch):
    gate = threading.Event()
    attempts = []

    def fake(host, port):
        attempts.append(host)
        if len(attempts) == 1:
            gate.wait(5.0)
            raise socket.gaierror(socket.EAI_AGAIN, "temporary failure")
        return [_addr("198.51.100.12")]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    threads, results, errors = _run_threads(
        [
            lambda: url_utils.resolve_target_ips("fail.example"),
            lambda: url_utils.resolve_target_ips("fail.example"),
        ]
    )
    _wait_for_waiters(1)
    gate.set()
    _join(threads)
    assert errors == [None, None]
    assert results == [[], []]
    assert attempts == ["fail.example"]
    assert url_utils.resolve_target_ips("fail.example") == ["198.51.100.12"]
    assert attempts == ["fail.example", "fail.example"]


class _FatalLookup(BaseException):
    pass


def test_singleflight_base_exception_propagates_to_all_waiters(monkeypatch):
    gate = threading.Event()
    attempts = []

    def fake(host, port):
        attempts.append(host)
        gate.wait(5.0)
        raise _FatalLookup("fatal")

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    threads, results, errors = _run_threads(
        [
            lambda: url_utils.resolve_target_ips("fatal.example"),
            lambda: url_utils.resolve_target_ips("fatal.example"),
        ]
    )
    _wait_for_waiters(1)
    gate.set()
    _join(threads)
    assert results == [None, None]
    assert all(isinstance(err, _FatalLookup) for err in errors)
    assert attempts == ["fatal.example"]


def test_timeout_returns_empty_and_allows_later_retry(monkeypatch):
    monkeypatch.setenv("SMART3W_DNS_TIMEOUT", "0")
    release = threading.Event()
    first_done = threading.Event()
    calls = []

    def fake(host, port):
        calls.append(host)
        if len(calls) == 1:
            release.wait(5.0)
            first_done.set()
            return [_addr("198.51.100.20")]
        return [_addr("198.51.100.21")]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    started = time.monotonic()
    assert url_utils.resolve_target_ips("slow.example") == []
    elapsed = time.monotonic() - started
    assert elapsed >= 0.08
    assert elapsed < 2.0
    assert calls == ["slow.example"]
    assert url_utils.resolve_target_ips("slow.example") == ["198.51.100.21"]
    assert calls == ["slow.example", "slow.example"]
    release.set()
    assert first_done.wait(2.0)
    # 迟到的旧查询结果不得回填/覆盖新结果
    assert url_utils.resolve_target_ips("slow.example") == ["198.51.100.21"]
    assert calls == ["slow.example", "slow.example"]


def test_clear_dns_cache_forces_refresh(monkeypatch):
    calls = []

    def fake(host, port):
        calls.append(host)
        return [_addr(f"198.51.100.{len(calls) + 30}")]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert url_utils.resolve_target_ips("clear.example") == ["198.51.100.31"]
    assert url_utils.resolve_target_ips("clear.example") == ["198.51.100.31"]
    assert len(calls) == 1
    url_utils.clear_dns_cache()
    assert url_utils.resolve_target_ips("clear.example") == ["198.51.100.32"]
    assert len(calls) == 2


def test_url_policy_revalidates_every_cached_address(monkeypatch):
    calls = []

    def fake(host, port):
        calls.append(host)
        return [_addr("93.184.216.34"), _addr("10.0.0.5")]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_IPS", "1")
    allowed = url_utils.url_policy_result("http://policy.example/secret")
    assert allowed.error is None
    assert allowed.resolved_ips == ("93.184.216.34", "10.0.0.5")
    monkeypatch.delenv("SMART3W_ALLOW_PRIVATE_IPS")
    blocked = url_utils.url_policy_result("http://policy.example/secret")
    assert blocked.error is not None
    assert "10.0.0.5" in blocked.error
    assert blocked.resolved_ips == ()
    assert url_utils.url_policy_error("http://policy.example/secret") is not None
    assert calls == ["policy.example"]
