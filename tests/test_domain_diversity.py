"""registrable_domain 与 select_diverse 的 eTLD+1 聚合行为。"""

import pytest

from smart3w_query import parse_query
from smart3w_rank import (
    authority_score,
    domain_of,
    finalize_results,
    registrable_domain,
    select_diverse,
)


def _urls(items):
    return [item["url"] for item in items]


def test_registrable_domain_aggregates_subdomains():
    for url in [
        "https://example.com/a",
        "https://www.example.com/b",
        "https://blog.example.com/c",
        "https://news.example.com/d",
        "https://deep.sub.example.com/e",
        "HTTPS://WWW.EXAMPLE.COM/F",
        "https://www.example.com./g",
        "example.com",
    ]:
        assert registrable_domain(url) == "example.com"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.bbc.co.uk/news", "bbc.co.uk"),
        ("https://news.bbc.co.uk/", "bbc.co.uk"),
        ("https://www.example.com.cn/a", "example.com.cn"),
        ("https://a.b.example.com.cn/a", "example.com.cn"),
        ("https://shop.example.com.au/", "example.com.au"),
        ("https://www.example.co.jp/", "example.co.jp"),
        ("https://www.example.ne.jp/", "example.ne.jp"),
        ("https://www.example.co.kr/", "example.co.kr"),
        ("https://www.example.com.hk/", "example.com.hk"),
        ("https://www.example.com.tw/", "example.com.tw"),
        ("https://www.example.com.sg/", "example.com.sg"),
        ("https://www.example.com.br/", "example.com.br"),
        ("https://www.example.org.uk/", "example.org.uk"),
        ("https://www.example.ac.uk/", "example.ac.uk"),
        ("https://www.example.gov.cn/", "example.gov.cn"),
        ("co.uk", "co.uk"),
    ],
)
def test_registrable_domain_multi_label_public_suffixes(url, expected):
    assert registrable_domain(url) == expected


def test_registrable_domain_distinguishes_registered_domains():
    assert registrable_domain("https://example.com") != registrable_domain("https://example.org")
    assert registrable_domain("https://www.bbc.co.uk") != registrable_domain("https://www.bbc.com")
    assert registrable_domain("https://a.example.com") != registrable_domain("https://b.example.net")
    assert registrable_domain("https://www.other.co.uk") == "other.co.uk"


def test_registrable_domain_handles_ip_localhost_and_single_label():
    assert registrable_domain("http://192.168.1.1:8080/path") == "192.168.1.1"
    assert registrable_domain("192.168.1.1") == "192.168.1.1"
    assert registrable_domain("http://[2001:db8::1]:8080/x") == "2001:db8::1"
    assert registrable_domain("[2001:DB8::1]:443") == "2001:db8::1"
    assert registrable_domain("http://localhost:8080/x") == "localhost"
    assert registrable_domain("localhost:3000") == "localhost"
    assert registrable_domain("http://intranet/") == "intranet"
    assert registrable_domain("intranet") == "intranet"


def test_registrable_domain_invalid_inputs_return_empty():
    for value in [
        "",
        "   ",
        "http://",
        "https:///path",
        "not a url",
        "http://exa mple.com/",
        "http://[bad",
        "https://example..com/",
        "ftp://",
    ]:
        assert registrable_domain(value) == ""
    assert registrable_domain(None) == ""  # type: ignore[arg-type]


def test_registrable_domain_unknown_suffix_falls_back_to_last_two_labels():
    # 已知局限：未收录的公共后缀/私有后缀按最后两个标签回退
    assert registrable_domain("https://www.example.co.zz/") == "co.zz"
    assert registrable_domain("https://a.github.io/") == "github.io"
    assert registrable_domain("https://999.999.999.999/") == "999.999.999.999"


def test_registrable_domain_does_not_change_existing_domain_helpers():
    assert domain_of("https://www.example.com/a") == "example.com"
    assert domain_of("https://blog.example.com/b") == "blog.example.com"
    assert authority_score("https://www.nasa.gov/mission") == 4
    assert authority_score("https://www.bbc.co.uk/news") == 3


def test_select_diverse_shares_quota_across_subdomains_of_same_registrable_domain():
    results = [
        {"url": "https://www.example.com/a", "title": "a"},
        {"url": "https://blog.example.com/b", "title": "b"},
        {"url": "https://news.example.com/c", "title": "c"},
        {"url": "https://example.com/d", "title": "d"},
        {"url": "https://other.org/e", "title": "e"},
        {"url": "https://www.other.org/f", "title": "f"},
    ]
    picked = select_diverse(results, 3, max_per_domain=2)
    assert _urls(picked) == [
        "https://www.example.com/a",
        "https://blog.example.com/b",
        "https://other.org/e",
    ]
    backfilled = select_diverse(results, 5, max_per_domain=2)
    assert _urls(backfilled) == [
        "https://www.example.com/a",
        "https://blog.example.com/b",
        "https://other.org/e",
        "https://www.other.org/f",
        "https://news.example.com/c",
    ]


def test_select_diverse_groups_multi_label_suffix_sites():
    results = [
        {"url": "https://www.bbc.co.uk/news/1", "title": "1"},
        {"url": "https://news.bbc.co.uk/2", "title": "2"},
        {"url": "https://sport.bbc.co.uk/3", "title": "3"},
        {"url": "https://www.other.co.uk/4", "title": "4"},
        {"url": "https://shop.example.com.cn/5", "title": "5"},
        {"url": "https://www.example.com.cn/6", "title": "6"},
    ]
    picked = select_diverse(results, 3, max_per_domain=1)
    assert _urls(picked) == [
        "https://www.bbc.co.uk/news/1",
        "https://www.other.co.uk/4",
        "https://shop.example.com.cn/5",
    ]
    backfilled = select_diverse(results, 5, max_per_domain=1)
    assert _urls(backfilled) == [
        "https://www.bbc.co.uk/news/1",
        "https://www.other.co.uk/4",
        "https://shop.example.com.cn/5",
        "https://news.bbc.co.uk/2",
        "https://sport.bbc.co.uk/3",
    ]


def test_select_diverse_handles_ip_and_localhost_urls():
    results = [
        {"url": "http://localhost:8080/a", "title": "a"},
        {"url": "http://localhost:3000/b", "title": "b"},
        {"url": "http://127.0.0.1/a", "title": "c"},
        {"url": "http://[::1]/b", "title": "d"},
        {"url": "https://example.com/e", "title": "e"},
    ]
    picked = select_diverse(results, 4, max_per_domain=1)
    assert _urls(picked) == [
        "http://localhost:8080/a",
        "http://127.0.0.1/a",
        "http://[::1]/b",
        "https://example.com/e",
    ]
    backfilled = select_diverse(results, 5, max_per_domain=1)
    assert _urls(backfilled) == [
        "http://localhost:8080/a",
        "http://127.0.0.1/a",
        "http://[::1]/b",
        "https://example.com/e",
        "http://localhost:3000/b",
    ]


def test_select_diverse_ignores_invalid_urls_for_domain_quota():
    results = [
        {"title": "no-url"},
        {"url": "", "title": "empty"},
        {"url": "not a url", "title": "bad"},
        {"url": "https://www.example.com/a", "title": "a"},
        {"url": "https://blog.example.com/b", "title": "b"},
        {"url": "https://other.org/c", "title": "c"},
    ]
    picked = select_diverse(results, 5, max_per_domain=1)
    assert [item["title"] for item in picked] == ["no-url", "empty", "bad", "a", "c"]


def test_select_diverse_preserves_order_fields_and_does_not_mutate():
    results = [
        {"url": "https://www.example.com/a", "title": "a", "rerank_score": 2.5, "authority": 3},
        {"url": "https://blog.example.com/b", "title": "b", "rerank_score": 2.4, "authority": 2},
        {"url": "https://news.example.com/c", "title": "c", "rerank_score": 2.3, "authority": 2},
        {"url": "https://other.org/d", "title": "d", "rerank_score": 2.2, "authority": 1},
    ]
    snapshot = [dict(item) for item in results]
    picked = select_diverse(results, 3, max_per_domain=2)
    assert _urls(picked) == [
        "https://www.example.com/a",
        "https://blog.example.com/b",
        "https://other.org/d",
    ]
    assert [item["rerank_score"] for item in picked] == [2.5, 2.4, 2.2]
    assert [item["authority"] for item in picked] == [3, 2, 1]
    assert picked[0] is results[0] and picked[1] is results[1] and picked[2] is results[3]
    assert results == snapshot
    assert list(picked[0].keys()) == list(snapshot[0].keys())


def test_select_diverse_count_zero_and_default_limit_unchanged():
    results = [{"url": f"https://www.example.com/{i}"} for i in range(4)]
    assert select_diverse(results, 0) is results
    picked = select_diverse(results, 4)
    assert _urls(picked) == [
        "https://www.example.com/0",
        "https://www.example.com/1",
        "https://www.example.com/2",
        "https://www.example.com/3",
    ]


def test_finalize_results_applies_diversity_without_reordering():
    parsed = parse_query("python")
    results = [
        {"title": "python a", "url": "https://www.example.com/a", "snippet": "python", "rerank_score": 2.5},
        {"title": "python b", "url": "https://blog.example.com/b", "snippet": "python", "rerank_score": 2.4},
        {"title": "python c", "url": "https://news.example.com/c", "snippet": "python", "rerank_score": 2.3},
        {"title": "python d", "url": "https://other.org/d", "snippet": "python", "rerank_score": 2.2},
    ]
    final = finalize_results(results, parsed, 3, "")
    assert _urls(final) == [
        "https://www.example.com/a",
        "https://blog.example.com/b",
        "https://other.org/d",
    ]
    scores = [item["rerank_score"] for item in final]
    assert scores == sorted(scores, reverse=True)
