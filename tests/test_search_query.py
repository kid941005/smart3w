"""查询操作符解析与本地过滤。"""

from datetime import datetime, timezone

from smart3w_query import matches_result, parse_query


def test_parse_query_operators():
    parsed = parse_query(
        'site:example.com python -site:evil.com "exact phrase" -spam '
        "lang:en after:2024-01 before:2025-06"
    )

    assert parsed.sites == ["example.com"]
    assert parsed.exclude_sites == ["evil.com"]
    assert parsed.phrases == ["exact phrase"]
    assert parsed.exclude_terms == ["spam"]
    assert parsed.language == "en"
    assert parsed.after == datetime(2024, 1, 1, tzinfo=timezone.utc)
    assert parsed.before == datetime(2025, 6, 30, 23, 59, 59, tzinfo=timezone.utc)
    assert parsed.cleaned == 'python "exact phrase"'
    assert parsed.has_filters is True


def test_parse_query_month_and_year_boundaries():
    month = parse_query("before:2024-02")
    year = parse_query("after:2023 before:2024")
    assert month.before == datetime(2024, 2, 29, 23, 59, 59, tzinfo=timezone.utc)
    assert year.after == datetime(2023, 1, 1, tzinfo=timezone.utc)
    assert year.before == datetime(2024, 12, 31, 23, 59, 59, tzinfo=timezone.utc)


def test_parse_query_ignores_invalid_dates_and_empty_site():
    parsed = parse_query("site: after:2024-13 before:nope hello")
    assert parsed.sites == []
    assert parsed.after is None
    assert parsed.before is None
    assert parsed.cleaned == "hello"


def test_matches_result_site_phrase_exclude_and_date():
    parsed = parse_query(
        'site:example.com -site:evil.com "exact phrase" -spam after:2024-01 before:2025-06'
    )
    good = {
        "title": "exact phrase python",
        "url": "https://docs.example.com/post",
        "published_at": "2024-05-01T00:00:00Z",
    }
    assert matches_result(parsed, good) is True

    wrong_site = {**good, "url": "https://other.com/post"}
    excluded_site = {**good, "url": "https://evil.com/post"}
    missing_date = {k: v for k, v in good.items() if k != "published_at"}
    too_old = {**good, "published_at": "2023-12-31T23:59:59Z"}
    no_phrase = {**good, "title": "python only"}
    spam = {**good, "title": "exact phrase python spam"}

    assert matches_result(parsed, wrong_site) is False
    assert matches_result(parsed, excluded_site) is False
    assert matches_result(parsed, missing_date) is False
    assert matches_result(parsed, too_old) is False
    assert matches_result(parsed, no_phrase) is False
    assert matches_result(parsed, spam) is False


def test_matches_result_without_date_filter_keeps_unknown_date():
    parsed = parse_query("python")
    assert matches_result(parsed, {"title": "python", "url": "https://example.com/a"}) is True
