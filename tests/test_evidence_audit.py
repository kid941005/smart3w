"""确定性证据审计模块的离线测试（无网络、无 LLM）。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from smart3w_evidence_audit import audit_report

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_verified_quotes_numbers_urls_and_chinese() -> None:
    sources = [
        {
            "url": "https://example.com/report?utm_source=news#top",
            "id": "E1",
            "content": 'The market grew by 12.5% in 2024. "Hello World" is the phrase.',
        },
        {
            "url": "https://Example.com:443/other",
            "evidence_id": "E2",
            "text": "增长 30% 的中国市场",
            "title": "中文来源",
        },
    ]
    report = (
        'According to [E1], "Hello   world" [E1] and 12.5% [E1].\n'
        "据 [E2]，“中国市场”增长 30% [E2]。\n"
        "See [report](https://example.com/report?utm_source=abc)."
    )

    result = audit_report(report, sources)

    assert result["success"] is True
    assert result["passRate"] == 1.0
    assert result["verifiedClaims"] == 4
    assert result["flaggedClaims"] == 0
    assert result["totalClaims"] == 4
    assert result["unknownUrls"] == []
    assert result["unfetchedUrls"] == []
    assert result["unknownEvidenceIds"] == []
    assert result["sourceCount"] == 2
    assert result["urlsChecked"] == 1
    claims = result["claims"]
    assert [(claim["kind"], claim["status"], claim["reason"]) for claim in claims] == [
        ("quote", "verified", "matched"),
        ("number", "verified", "matched"),
        ("quote", "verified", "matched"),
        ("number", "verified", "matched"),
    ]
    assert claims[0]["text"] == "Hello   world"
    assert claims[0]["evidence_ids"] == ["E1"]
    assert claims[0]["source_indices"] == [0]
    assert claims[0]["source_checks"][0]["found"] is True
    assert claims[2]["text"] == "中国市场"
    assert claims[2]["evidence_ids"] == ["E2"]
    assert claims[2]["source_indices"] == [1]
    assert "E2" not in claims[0]["evidence_ids"]


def test_quote_whitespace_case_and_punctuation_are_conservative() -> None:
    sources = [{"url": "https://example.com/a", "id": "E1", "content": 'hello world. "Hello. World" is fine.'}]
    report = '"  HELLO   World " [E1]. "hello, world" [E1]. "Hello. World" [E1].'

    result = audit_report(report, sources)

    assert [claim["status"] for claim in result["claims"]] == ["verified", "flagged", "verified"]
    assert result["claims"][1]["reason"] == "not_found"
    assert result["passRate"] == pytest.approx(2 / 3)


def test_url_normalization_dedupe_and_unknown_urls() -> None:
    sources = [{"url": "https://example.com/path?b=2&a=1&utm_medium=z", "id": "E1", "content": "ok"}]
    report = (
        "Check https://EXAMPLE.com:443/path?utm_source=a&b=2&a=1#frag "
        "and https://example.com/path?a=1&b=2. "
        "Also https://unknown.example/x, https://unknown.example/x?utm_campaign=c and "
        "https://unknown.example/x."
    )

    result = audit_report(report, sources)

    assert result["unknownUrls"] == ["https://unknown.example/x"]
    assert result["unfetchedUrls"] == []
    assert result["urlsChecked"] == 2
    assert result["sourceCount"] == 1
    assert result["claims"] == []
    assert result["success"] is False
    assert result["passRate"] == 0.0


def test_unfetched_sources_from_empty_content_and_fetched_false() -> None:
    sources = [
        {"url": "https://a.example", "id": "E1", "content": "   ", "fetched": True},
        {"url": "https://b.example", "id": "E2", "content": "42 alpha", "fetched": False},
        {"url": "https://c.example", "id": "E3", "body": "42 alpha", "fetched": True},
    ]
    report = '"alpha" [E1]. 42 [E2]. 42 [E3]. See https://a.example and https://b.example.'

    result = audit_report(report, sources)

    assert result["unfetchedUrls"] == ["https://a.example/", "https://b.example/"]
    assert result["unknownUrls"] == []
    assert result["verifiedClaims"] == 1
    assert result["flaggedClaims"] == 2
    assert [claim["reason"] for claim in result["claims"]] == [
        "unfetched_source",
        "unfetched_source",
        "matched",
    ]
    assert result["claims"][0]["source_checks"][0]["fetched"] is False
    assert result["claims"][0]["source_checks"][0]["found"] is None
    assert result["claims"][2]["source_checks"][0]["found"] is True
    assert result["passRate"] == pytest.approx(1 / 3)
    assert result["success"] is False


def test_unknown_evidence_ids_flag_claims_and_emit_evidence_ref() -> None:
    sources = [{"url": "https://example.com", "id": "E1", "content": "alpha"}]
    report = '"alpha" [E99]. "alpha" [E1] [E42]. See [E7] for details. [e01]'

    result = audit_report(report, sources)

    assert result["unknownEvidenceIds"] == ["E99", "E42", "E7"]
    assert result["verifiedClaims"] == 0
    assert result["flaggedClaims"] == 3
    claims = result["claims"]
    assert claims[0]["reason"] == "unknown_evidence_id"
    assert claims[0]["unknown_evidence_ids"] == ["E99"]
    assert claims[0]["status"] == "flagged"
    assert claims[1]["reason"] == "unknown_evidence_id"
    assert claims[1]["unknown_evidence_ids"] == ["E42"]
    assert claims[1]["source_indices"] == [0]
    assert claims[1]["source_checks"][0]["found"] is True
    assert claims[2]["kind"] == "evidence_ref"
    assert claims[2]["text"] == "[E7]"
    assert claims[2]["status"] == "flagged"
    assert result["success"] is False


def test_evidence_ids_parameter_recognizes_but_unbound_ids_cannot_verify() -> None:
    sources = [{"url": "https://example.com", "content": "alpha"}]
    report = '"alpha" [E7].'

    result = audit_report(report, sources, evidence_ids=["E7"])

    assert result["unknownEvidenceIds"] == []
    assert result["claims"][0]["reason"] == "unresolved_evidence"
    assert result["claims"][0]["unresolved_evidence_ids"] == ["E7"]
    assert result["flaggedClaims"] == 1
    assert result["success"] is False


def test_multiple_references_require_all_sources_to_contain_assertion() -> None:
    sources = [
        {"url": "https://a.example", "id": "E1", "content": "alpha beta gamma 42"},
        {"url": "https://b.example", "id": "E2", "content": "alpha 42"},
    ]
    report = '"alpha" [E1][E2]. "beta" [E1][E2]. "delta" [E1, E2]. 42 [E1][E2].'

    result = audit_report(report, sources)

    assert [claim["status"] for claim in result["claims"]] == ["verified", "flagged", "flagged", "verified"]
    assert [claim["reason"] for claim in result["claims"]] == [
        "matched",
        "partial_match",
        "not_found",
        "matched",
    ]
    assert result["claims"][1]["source_indices"] == [0, 1]
    assert [check["found"] for check in result["claims"][1]["source_checks"]] == [True, False]
    assert [check["found"] for check in result["claims"][2]["source_checks"]] == [False, False]
    assert result["verifiedClaims"] == 2
    assert result["flaggedClaims"] == 2
    assert result["passRate"] == 0.5
    assert result["success"] is False


def test_number_boundaries_and_semantics() -> None:
    content = "There are 12 apples, 1.5 liters, 1,000 users, 50% growth, version 3.14, temp -5, and 100 %."
    sources = [{"url": "https://nums.example", "id": "E1", "content": content}]
    tokens = ["1", "12", "1.5", "1,000", "50", "50%", "3.14", "-5", "100%", "3", "14", "100"]
    report = " ".join(f"{token} [E1]." for token in tokens)

    result = audit_report(report, sources)

    statuses = {claim["text"]: claim["status"] for claim in result["claims"]}
    assert statuses == {
        "1": "flagged",
        "12": "verified",
        "1.5": "verified",
        "1,000": "verified",
        "50": "flagged",
        "50%": "verified",
        "3.14": "verified",
        "-5": "verified",
        "100%": "verified",
        "3": "flagged",
        "14": "flagged",
        "100": "flagged",
    }
    reasons = {claim["text"]: claim["reason"] for claim in result["claims"]}
    assert reasons["1"] == "not_found"
    assert reasons["50"] == "not_found"
    assert reasons["100"] == "not_found"
    assert result["verifiedClaims"] == 7
    assert result["flaggedClaims"] == 5
    assert result["passRate"] == pytest.approx(7 / 12)


def test_uncited_quotes_and_numbers_are_flagged() -> None:
    sources = [{"url": "https://example.com", "id": "E1", "content": "uncited quote 42"}]
    report = 'The quote is "uncited quote" and the number is 42.'

    result = audit_report(report, sources)

    assert result["verifiedClaims"] == 0
    assert result["flaggedClaims"] == 2
    assert [claim["reason"] for claim in result["claims"]] == ["uncited_claim", "uncited_claim"]
    assert all(claim["source_indices"] == [] for claim in result["claims"])
    assert all(claim["source_checks"] == [] for claim in result["claims"])
    assert result["passRate"] == 0.0
    assert result["success"] is False


def test_no_claims_and_empty_input_are_fail_closed() -> None:
    empty = audit_report("", [])
    assert empty == {
        "success": False,
        "passRate": 0.0,
        "verifiedClaims": 0,
        "flaggedClaims": 0,
        "totalClaims": 0,
        "unknownUrls": [],
        "unfetchedUrls": [],
        "unknownEvidenceIds": [],
        "claims": [],
        "sourceCount": 0,
        "urlsChecked": 0,
    }
    prose = audit_report("Plain prose without any assertions.", [{"url": "https://a.example", "content": "x"}])
    assert prose["success"] is False
    assert prose["passRate"] == 0.0
    assert prose["totalClaims"] == 0
    assert prose["sourceCount"] == 1
    assert prose["urlsChecked"] == 0


def test_markdown_code_links_lists_and_heading_do_not_create_false_claims() -> None:
    sources = [
        {
            "url": "https://example.com",
            "id": "E1",
            "content": "verified quote 42 中文引文",
        }
    ]
    report = "\n".join(
        [
            "# Report",
            "",
            '- "verified quote" [E1].',
            "1. 42 [E1].",
            "",
            "```python",
            "x = 999",
            '"not a claim"',
            "```",
            "",
            "Inline `123` and [link](https://example.com) should not become claims.",
            "",
            '"中文引文" [E1].',
        ]
    )

    result = audit_report(report, sources)

    assert result["verifiedClaims"] == 3
    assert result["flaggedClaims"] == 0
    assert [claim["text"] for claim in result["claims"]] == ["verified quote", "42", "中文引文"]
    assert result["urlsChecked"] == 1
    assert result["unknownUrls"] == []
    assert result["success"] is True
    assert result["passRate"] == 1.0


def test_url_only_citations_and_unknown_url_attribution() -> None:
    sources = [{"url": "https://a.example/page", "id": "E1", "content": "alpha 42"}]
    report = '"alpha" https://a.example/page. 42 [E1] https://unknown.example/x. "alpha" https://unknown.example/y.'

    result = audit_report(report, sources)

    assert result["unknownUrls"] == ["https://unknown.example/x", "https://unknown.example/y"]
    assert [claim["reason"] for claim in result["claims"]] == ["matched", "unknown_url", "unknown_url"]
    assert result["claims"][0]["evidence_ids"] == []
    assert result["claims"][0]["urls"] == ["https://a.example/page"]
    assert result["claims"][0]["source_indices"] == [0]
    assert result["claims"][1]["unknown_urls"] == ["https://unknown.example/x"]
    assert result["verifiedClaims"] == 1
    assert result["flaggedClaims"] == 2
    assert result["success"] is False


def test_unknown_url_without_assertion_is_reported_without_claim() -> None:
    sources = [{"url": "https://a.example", "id": "E1", "content": "alpha"}]
    report = "See https://unknown.example/z for more."

    result = audit_report(report, sources)

    assert result["unknownUrls"] == ["https://unknown.example/z"]
    assert result["claims"] == []
    assert result["success"] is False
    assert result["passRate"] == 0.0


def test_reference_style_definition_unknown_url_cannot_hide_from_audit() -> None:
    """P2-14：引用定义里的未知 URL 必须被审计，不能借定义行绕过。"""
    sources = [{"url": "https://a.example/page", "id": "E1", "content": "alpha"}]
    report = '"alpha" [E1].\n\n[E1]: https://unknown-evil.example/fake\n'

    result = audit_report(report, sources)

    # [E1] 在 Markdown 中也是指向该定义的快捷引用，因此断言同时带上了未知 URL。
    assert result["verifiedClaims"] == 0
    assert result["flaggedClaims"] == 1
    assert result["claims"][0]["reason"] == "unknown_url"
    assert result["unknownUrls"] == ["https://unknown-evil.example/fake"]
    assert result["urlsChecked"] == 1
    assert result["success"] is False


def test_reference_style_links_resolve_known_source_urls() -> None:
    """P2-14：完整/折叠/快捷引用链接应按目标 URL 归属到来源。"""
    sources = [{"url": "https://a.example/page", "content": "alpha 42"}]
    report = '"alpha" [report][src]. 42 [src][]. "alpha" [src].\n\n[src]: <https://a.example/page> "Source"\n'

    result = audit_report(report, sources)

    assert [claim["status"] for claim in result["claims"]] == [
        "verified",
        "verified",
        "verified",
    ]
    assert result["unknownUrls"] == []
    assert result["unfetchedUrls"] == []
    assert result["urlsChecked"] == 1
    assert result["success"] is True


def test_reference_style_link_unknown_target_flags_claim() -> None:
    """P2-14：引用式链接指向未知 URL 时断言应被标记 unknown_url。"""
    sources = [{"url": "https://a.example/page", "content": "alpha"}]
    report = '"alpha" [report][evil].\n\n[evil]: https://unknown-evil.example/fake\n'

    result = audit_report(report, sources)

    assert result["unknownUrls"] == ["https://unknown-evil.example/fake"]
    assert result["flaggedClaims"] == 1
    assert result["claims"][0]["reason"] == "unknown_url"
    assert result["claims"][0]["unknown_urls"] == ["https://unknown-evil.example/fake"]
    assert result["success"] is False


def test_curly_single_quotes_and_ascii_sentence_punctuation() -> None:
    sources = [{"url": "https://example.com", "id": "E1", "content": "quote. here 42"}]
    report = "It said ‘Quote. Here’ [E1] and 42 [E1]! Really?"

    result = audit_report(report, sources)

    assert result["verifiedClaims"] == 2
    assert result["flaggedClaims"] == 0
    assert [claim["text"] for claim in result["claims"]] == ["Quote. Here", "42"]
    assert result["success"] is True


def test_cli_reads_files_prints_json_and_fail_on_flagged(tmp_path: Path) -> None:
    report_path = tmp_path / "answer.md"
    sources_path = tmp_path / "sources.json"
    report_path.write_text('"alpha" [E1].', encoding="utf-8")
    sources_path.write_text(
        json.dumps({"sources": [{"url": "https://a.example", "id": "E1", "content": "alpha"}]}),
        encoding="utf-8",
    )
    script = str(REPO_ROOT / "scripts" / "evidence_audit.py")
    command = [sys.executable, script, "--report", str(report_path), "--sources", str(sources_path)]

    passed = subprocess.run(
        command + ["--fail-on-flagged"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        check=False,
    )
    assert passed.returncode == 0, passed.stderr
    payload = json.loads(passed.stdout)
    assert payload["success"] is True
    assert payload["verifiedClaims"] == 1

    report_path.write_text("The number is 42.", encoding="utf-8")
    failed = subprocess.run(
        command + ["--fail-on-flagged"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        check=False,
    )
    assert failed.returncode == 1
    failed_payload = json.loads(failed.stdout)
    assert failed_payload["flaggedClaims"] == 1
    assert failed_payload["claims"][0]["reason"] == "uncited_claim"

    sources_path.write_text("not json", encoding="utf-8")
    broken = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        check=False,
    )
    assert broken.returncode == 2
