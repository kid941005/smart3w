"""近重复去重的增量重排与兼容性回归测试。"""

import copy
import random
from collections import Counter
from datetime import datetime, timezone
from difflib import SequenceMatcher

import smart3w_rank as rank_mod
from smart3w_rank import dedupe_results

_FIXED_NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


class _FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return _FIXED_NOW if tz is None else _FIXED_NOW.astimezone(tz)


def _legacy_dedupe(results, query, intent=""):
    """优化前的两轮全量 rank_result 参考实现（固定时钟下对照）。"""
    items = [dict(item) for item in results if isinstance(item, dict) and item.get("url")]
    for item in items:
        rank_mod.rank_result(item, query, intent)
    merged = []
    for item in items:
        duplicate = next(
            (existing for existing in merged if rank_mod._near_duplicate(existing, item)),
            None,
        )
        if duplicate is None:
            merged.append(item)
        else:
            rank_mod._merge_duplicate(duplicate, item)
    for item in merged:
        rank_mod.rank_result(item, query, intent)
    return merged


def test_near_duplicate_prefilter_matches_sequence_matcher_at_boundaries():
    rng = random.Random(20261226)
    for _ in range(400):
        alphabet = rng.choice(["ab", "abc ", "aab ", "xyz 中文"])
        left = "".join(rng.choice(alphabet) for _ in range(rng.choice([0, 5, 19, 20, 40, 199, 200, 201, 260, 360])))
        if left and rng.random() < 0.5:
            chars = list(left)
            for _ in range(rng.randint(1, 4)):
                index = rng.randrange(len(chars))
                if rng.random() < 0.5:
                    chars[index] = rng.choice(alphabet)
                else:
                    chars.insert(index, rng.choice(alphabet))
            right = "".join(chars)
        else:
            right = "".join(
                rng.choice(alphabet) for _ in range(rng.choice([0, 5, 19, 20, 40, 199, 200, 201, 260, 360]))
            )
        left_features = rank_mod._NearDuplicateFeatures(left, left, Counter(left))
        right_features = rank_mod._NearDuplicateFeatures(right, right, Counter(right))
        expected = (
            len(left) >= 20
            and len(right) >= 20
            and (left == right or SequenceMatcher(None, left, right).ratio() >= 0.9)
        )
        assert rank_mod._fingerprints_near(left_features, right_features) is expected

    left = "same title words repeated enough for duplicate detection"
    right = " ".join(reversed(left.split()))
    assert rank_mod._near_duplicate(
        {"url": "https://a.example/1", "title": left},
        {"url": "https://b.example/1", "title": right},
    ) == (
        rank_mod._fingerprint({"title": left}) == rank_mod._fingerprint({"title": right})
        or SequenceMatcher(
            None,
            rank_mod._fingerprint({"title": left}),
            rank_mod._fingerprint({"title": right}),
        ).ratio()
        >= 0.9
    )


def test_dedupe_caches_features_and_skips_them_for_url_duplicates(monkeypatch):
    calls = []
    original = rank_mod._near_duplicate_features

    def counting_features(result):
        calls.append(result.get("url"))
        return original(result)

    monkeypatch.setattr(rank_mod, "_near_duplicate_features", counting_features)
    alphabets = ["abcdef", "ghijkl", "mnopqr", "stuvwx"]
    unique_items = []
    for i, alphabet in enumerate(alphabets):
        rotations = [alphabet[j:] + alphabet[:j] for j in range(len(alphabet))]
        unique_items.append(
            {
                "title": " ".join(rotations),
                "url": f"https://unique.example/{i}",
                "snippet": " ".join(reversed(rotations)),
            }
        )
    merged = dedupe_results(unique_items, "distinct topic")
    assert len(merged) == 4
    assert len(calls) == 4
    assert sorted(calls) == sorted(item["url"] for item in unique_items)

    calls.clear()
    url_duplicates = [
        {
            "title": "same canonical page",
            "url": "https://same.example/page",
            "snippet": f"variant snippet {i} with a shared canonical address",
            "provider": "deepseek",
            "score": 0.74996 + i,
        }
        for i in range(4)
    ]
    merged = dedupe_results(url_duplicates, "canonical page")
    assert len(merged) == 1
    assert calls == []


def test_dedupe_recomputes_cached_features_after_merge_changes_source(monkeypatch):
    monkeypatch.setattr(rank_mod, "datetime", _FrozenDateTime)
    calls = []
    original = rank_mod._near_duplicate_features

    def counting_features(result):
        calls.append(result.get("title"))
        return original(result)

    monkeypatch.setattr(rank_mod, "_near_duplicate_features", counting_features)
    old = {
        "title": "legacy unrelated gardening note",
        "url": "https://old.example/item",
        "snippet": "",
        "provider": "deepseek",
        "score": 0.2,
    }
    unrelated = {
        "title": "completely separate marine biology lecture",
        "url": "https://other.example/ocean",
        "snippet": "coral reef taxonomy and classification",
    }
    improved = {
        "title": "python asyncio event loop reference documentation",
        "url": "https://old.example/item",
        "snippet": "python asyncio event loop reference documentation details",
        "provider": "deepseek",
        "score": 2.8,
    }
    duplicate_after_merge = {
        "title": improved["title"],
        "url": "https://replica.example/asyncio",
        "snippet": improved["snippet"],
        "provider": "tavily",
        "score": 0.6,
    }
    merged = dedupe_results([old, unrelated, improved, duplicate_after_merge], "python asyncio event loop")
    assert len(merged) == 2
    assert merged[0]["url"] == improved["url"]
    assert merged[0]["title"] == improved["title"]
    assert merged[1]["url"] == unrelated["url"]
    assert calls.count(old["title"]) == 1
    assert calls.count(improved["title"]) == 2
    assert len(calls) == 4


def test_dedupe_preserves_second_pass_provider_rounding(monkeypatch):
    monkeypatch.setattr(rank_mod, "datetime", _FrozenDateTime)
    cases = [
        ("deepseek", 0.74996),
        ("deepseek", 0.74995),
        ("deepseek", 1.49995),
        ("tavily", 0.59996),
        ("tavily", 0.29996),
        ("tavily", 0.29995),
        ("searxng", 0.74996),
    ]
    for provider, score in cases:
        raw = {
            "title": f"{provider} rounding boundary screening",
            "url": f"https://provider.example/{provider}/{score}",
            "snippet": "provider signal and quality boundary sample",
            "provider": provider,
            "score": score,
        }
        expected = copy.deepcopy(raw)
        rank_mod.rank_result(expected, "rounding boundary")
        rank_mod.rank_result(expected, "rounding boundary")
        actual = dedupe_results([copy.deepcopy(raw)], "rounding boundary")
        assert actual == [expected], (provider, score)


_WORDS = [
    "python",
    "asyncio",
    "event",
    "loop",
    "rust",
    "async",
    "runtime",
    "tokio",
    "space",
    "telescope",
    "quantum",
    "computing",
    "guide",
    "tutorial",
    "docs",
    "神经网络",
    "量子计算",
    "教程",
    "最新",
    "example",
    "search",
    "foo_bar",
]
_DOMAINS = ["docs.python.org", "github.com", "a.example", "b.example", "medium.com", "spam.example"]
_QUERIES = [
    "python asyncio event loop",
    "rust async runtime",
    "量子 计算 教程",
    "space telescope launch",
    "site:example.com python",
    "search",
]
_DATES = [
    "2026-12-25T00:00:00Z",
    "2026-12-20T12:30:00+08:00",
    "2025-01-01T00:00:00Z",
    "2026-12-26T03:59:59Z",
    "not-a-date",
    "",
]


def _make_item(rng, seed, index, title, snippet):
    item = {
        "title": title,
        "snippet": snippet,
        "url": f"https://{rng.choice(_DOMAINS)}/{seed}/{index}",
    }
    if rng.random() < 0.35:
        item["summary"] = " ".join(rng.choice(_WORDS) for _ in range(rng.randrange(0, 10)))
    if rng.random() < 0.75:
        item["provider"] = rng.choice(["deepseek", "tavily", "searxng", "unknown", None])
        item["score"] = rng.choice([0.74996, 0.75, 1.49995, 0.59996, 0.29996, 0.3, 2.6, 0.123456])
    if rng.random() < 0.35:
        item["provider_score"] = rng.choice([0.74996, 0.59996, 0.29996, round(rng.uniform(0, 3), 5)])
    if rng.random() < 0.4:
        item["providers"] = rng.sample(["deepseek", "tavily", "searxng", "fusion"], rng.randrange(0, 3))
    if rng.random() < 0.4:
        item["engines"] = rng.sample(["google", "bing", "deepseek", "tavily"], rng.randrange(0, 3))
    if rng.random() < 0.3:
        item["published_at"] = rng.choice(_DATES)
        item["published_at_source"] = rng.choice(["json-ld", "meta", None])
    if rng.random() < 0.25:
        item["authority"] = rng.choice([-1, 0, 2, 4, True, "2", None])
    if rng.random() < 0.25:
        item["provider_rank"] = rng.choice([0, 1, 2, 999, None])
    if rng.random() < 0.25:
        item["positions"] = rng.choice([[1], [2, 5], [], [True, 3], None])
    if rng.random() < 0.25:
        item["engine_positions"] = rng.choice([{}, {"google": 2, "bing": 1}, {"google": None}, {"": 1}])
    if rng.random() < 0.25:
        item["extra"] = rng.choice([{}, {"a": 1, "b": None}, {"a": "", "c": [1]}, None])
    if rng.random() < 0.15:
        item.pop(rng.choice(["title", "snippet", "url"]), None)
    if rng.random() < 0.1:
        item["title"] = rng.choice(["", None])
    return item


def _make_corpus(seed):
    rng = random.Random(10_000 + seed)
    items = []
    contents = []
    for index in range(rng.randrange(0, 15)):
        roll = rng.random()
        if contents and roll < 0.3:
            item = copy.deepcopy(rng.choice(items if rng.random() < 0.55 else contents))
            if "url" in item and rng.random() < 0.6:
                item["url"] = f"https://mirror.example/{seed}/{index}"
            if "title" in item and isinstance(item["title"], str) and rng.random() < 0.55:
                item["title"] = item["title"] + rng.choice([" extra", ""])
            if "snippet" in item and isinstance(item["snippet"], str) and rng.random() < 0.55:
                item["snippet"] = item["snippet"][: max(0, len(item["snippet"]) // 2)] + rng.choice([" guide", ""])
            item["provider"] = rng.choice(["deepseek", "tavily", None])
            item["score"] = rng.choice([0.74996, 0.59996, 0.29996, 0.75, 2.1])
            items.append(item)
            continue
        title = " ".join(rng.choice(_WORDS) for _ in range(rng.randrange(0, 9)))
        snippet = " ".join(rng.choice(_WORDS) for _ in range(rng.randrange(0, 22)))
        if rng.random() < 0.12:
            snippet = " ".join(rng.choice(_WORDS) for _ in range(55))
        item = _make_item(rng, seed, index, title, snippet)
        items.append(item)
        contents.append(copy.deepcopy(item))
    if rng.random() < 0.15:
        items.append({"title": "missing url"})
    if rng.random() < 0.1:
        items.append("non-dict")
    return items, rng.choice(_QUERIES), rng.choice(["", "tutorial", "docs"])


def test_dedupe_matches_frozen_legacy_double_pass_corpus(monkeypatch):
    monkeypatch.setattr(rank_mod, "datetime", _FrozenDateTime)
    for seed in range(35):
        items, query, intent = _make_corpus(seed)
        expected = _legacy_dedupe(copy.deepcopy(items), query, intent)
        actual = dedupe_results(copy.deepcopy(items), query, intent)
        assert actual == expected, f"parity mismatch for seed {seed}"
