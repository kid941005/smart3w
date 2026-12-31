"""P1 agent-search quality: multi-source default, event folding, title dates and routing metadata."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_core as core  # noqa: E402
import smart3w_provider_config as cfg  # noqa: E402
import smart3w_rank as rank_mod  # noqa: E402
from smart3w_dates import published_at_from_title  # noqa: E402
from smart3w_rank import dedupe_results  # noqa: E402


def _isolate_routing(monkeypatch, tmp_path):
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(tmp_path / "provider_config.json"))
    for name in ("SMART3W_SEARCH_PROVIDER", "SMART3W_SEARCH_FREE_PROVIDERS", "SMART3W_SEARCH_FALLBACKS"):
        monkeypatch.delenv(name, raising=False)


def test_absent_provider_and_saved_default_route_to_multi_fusion(monkeypatch, tmp_path):
    _isolate_routing(monkeypatch, tmp_path)
    chain = ["deepseek", "yuanbao", "exa", "firecrawl", "searxng"]
    monkeypatch.setattr(
        core,
        "resolve_chain",
        lambda requested, *args, **kwargs: (["searxng"] if requested == "searxng" else list(chain), []),
    )
    calls = []

    corpus = {
        "deepseek": ("压电风扇供应链深度报告", "https://deepseek.example.com/a"),
        "yuanbao": ("汉得利压电散热模组量产进展", "https://yuanbao.example.org/b"),
        "exa": ("奥迪威MEMS压电风扇业务解读", "https://exa.example.net/c"),
        "firecrawl": ("全球压电风扇市场规模统计", "https://firecrawl.example.io/d"),
        "searxng": ("压电陶瓷材料基础教程", "https://searxng.example.cn/e"),
    }

    def row(name):
        title, url = corpus[name]
        return {
            "title": title,
            "url": url,
            "snippet": "压电风扇散热厂商进展",
            "provider": name,
            "provider_rank": 0,
            "engines": [name],
        }

    def fake_external(name, *args, **kwargs):
        calls.append(name)
        return [row(name)]

    def fake_searxng(*args, **kwargs):
        calls.append("searxng")
        return {"success": True, "instance": "https://searx.example", "results": [row("searxng")], "result_count": 1}

    monkeypatch.setattr(core, "search_external", fake_external)
    monkeypatch.setattr(core, "_search_searxng", fake_searxng)
    default = core.search_web("压电风扇 国内厂商")
    assert default["success"] is True and default["provider"] == "fusion"
    assert default["provider_requested"] == "multi"
    assert default["fusion"]["mode"] == "balanced"
    assert set(default["providers_succeeded"]) == set(chain)
    assert default["result_count"] == len(chain)
    assert cfg.resolve_requested_provider("") == "multi"

    calls.clear()
    cfg.set_default_provider("multi")
    saved = core.search_web("压电风扇 国内厂商")
    assert saved["provider"] == "fusion" and saved["provider_requested"] == "multi"
    assert saved["providers_succeeded"] == default["providers_succeeded"]
    # Explicit single-source selection still overrides the saved multi default.
    calls.clear()
    explicit = core.search_web("压电风扇 国内厂商", provider="searxng")
    assert explicit["success"] is True and explicit["provider"] == "searxng"
    assert explicit["provider_requested"] == "searxng"
    assert explicit["providers_succeeded"] == ["searxng"]
    assert calls == ["searxng"]


def test_rumeng_same_event_cluster_keeps_one_row_and_reports_two_folded():
    rows = [
        {
            "title": "锐盟半导体完成数千万元融资",
            "url": "https://finance.sina.com.cn/tech/ruimeng-a",
            "snippet": "锐盟半导体完成数千万元融资，用于产品研发。",
            "provider": "exa",
            "engines": ["exa"],
        },
        {
            "title": "锐盟半导体完成数千万元A轮融资_新浪财经",
            "url": "https://m.sina.cn/tech/ruimeng-b?utm_source=feed#comments",
            "snippet": "锐盟半导体完成数千万元融资，用于产品研发。",
            "provider": "deepseek",
            "engines": ["deepseek"],
        },
        {
            "title": "锐盟半导体完成数千万元A轮融资-36氪",
            "url": "https://36kr.com/p/ruimeng-c",
            "snippet": "锐盟半导体完成数千万元融资，用于产品研发。",
            "provider": "yuanbao",
            "engines": ["yuanbao"],
        },
        {
            "title": "新能源汽车产业链周报：电驱与功率器件",
            "url": "https://industry.example.cn/weekly-auto",
            "snippet": "新能源汽车产业链观察。",
            "provider": "firecrawl",
            "engines": ["firecrawl"],
        },
        {
            "title": "锐盟半导体完成新一轮融资",
            "url": "https://different-event.example.cn/ruimeng-new",
            "snippet": "新一轮融资信息。",
            "provider": "exa",
        },
    ]
    out = dedupe_results(rows, "锐盟半导体 融资")
    main = next(row for row in out if "ruimeng" in row["url"] or "36kr" in row["url"])
    assert main["duplicates"] == 2
    assert len([row for row in out if row.get("duplicates") == 2]) == 1
    assert len(out) == 3  # event + unrelated industry report + explicitly different financing event
    assert {"exa", "deepseek", "yuanbao"} <= set(main["engines"])
    assert any(row["provider"] == "firecrawl" for row in out)


def test_event_url_key_normalizes_mobile_tracking_and_title_similarity_is_conservative():
    assert rank_mod._event_url_key("https://m.sina.cn/a/b/?utm_source=x&id=2#c") == rank_mod._event_url_key("https://www.sina.cn/a/b?id=2")
    assert rank_mod._event_url_key("https://news.example.cn/p/1/amp") == rank_mod._event_url_key("https://news.example.cn/p/1")
    def matches(left, right):
        return rank_mod._event_titles_match(rank_mod._event_title_features(left), rank_mod._event_title_features(right))

    assert matches("锐盟半导体完成数千万元融资", "锐盟半导体完成数千万元A轮融资_新浪财经")
    assert not matches("锐盟半导体完成数千万元融资", "锐盟半导体完成新一轮融资")
    assert not matches("苹果发布新款手机", "苹果发布新款电脑")
    assert not matches("Transports - Model Context Protocol (2025-03-26)", "Transports - Model Context Protocol")
    assert not matches("Transports - Model Context Protocol (2025-03-26)", "Transports - Model Context Protocol (2025-06-18)")
    assert not matches("python a", "python b")


def test_title_date_fills_missing_only_and_provider_metadata_wins():
    assert published_at_from_title("瑞声科技2026-05-29发布一季度业绩") == ("2026-05-29", "title")
    assert published_at_from_title("2026年5月29日 某公司完成融资_新浪财经") == ("2026-05-29", "title")
    for title in ("版本 2026.13.40 正式发布", "2026/2/30 无效日期", "公司融资-36氪", "明天发布新品"):
        assert published_at_from_title(title) is None
    now = datetime(2026, 12, 31, tzinfo=timezone.utc)
    row = {"title": "瑞声科技2026-05-29发布一季度业绩", "url": "https://example.com/a", "snippet": "发布业绩", "provider": "deepseek"}
    rank_mod.rank_result(row, "瑞声科技 业绩", now=now)
    assert row["published_at"] == "2026-05-29" and row["published_at_source"] == "title"
    assert row["freshness"] == round(rank_mod.freshness_score("2026-05-29", now), 4)
    provider_row = {"title": "瑞声科技2026-05-29发布一季度业绩", "url": "https://example.com/a", "snippet": "发布业绩", "provider": "deepseek", "published_at": "2020-01-01T00:00:00Z", "published_at_source": "json-ld"}
    rank_mod.rank_result(provider_row, "瑞声科技 业绩", now=now)
    assert provider_row["published_at"] == "2020-01-01T00:00:00Z" and provider_row["published_at_source"] == "json-ld"
