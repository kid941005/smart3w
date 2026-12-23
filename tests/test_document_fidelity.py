"""文档保真与 OCR 降级回归测试（离线；动态生成真实 PDF/DOCX 与伪 tesseract）。"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_document  # noqa: E402
from smart3w_document import DocumentError, extract_document_file  # noqa: E402

BT = chr(96)
OCR_ENV_VARS = (
    "SMART3W_OCR_ENABLED",
    "SMART3W_TESSERACT_CMD",
    "SMART3W_OCR_LANG",
    "SMART3W_OCR_MAX_PAGES",
    "SMART3W_OCR_PAGE_TIMEOUT",
    "SMART3W_OCR_RENDER_DPI",
    "SMART3W_OCR_MIN_TEXT_CHARS",
)

FAKE_OCR_SCRIPT = """import json
import os
import pathlib
import sys
import time

image = sys.argv[1]
record = os.environ.get("FAKE_OCR_RECORD")
if record:
    entry = {"argv": sys.argv[1:]}
    try:
        from PIL import Image
        with Image.open(image) as img:
            entry["size"] = list(img.size)
            entry["format"] = img.format
    except Exception as exc:
        entry["image_error"] = str(exc)
    with open(record, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + chr(10))
sleep_for = os.environ.get("FAKE_OCR_SLEEP")
if sleep_for:
    time.sleep(float(sleep_for))
state_file = pathlib.Path(os.environ["FAKE_OCR_STATE"])
calls = int(state_file.read_text(encoding="utf-8")) if state_file.exists() else 0
state_file.write_text(str(calls + 1), encoding="utf-8")
fail_at = json.loads(os.environ.get("FAKE_OCR_FAIL_AT", "[]"))
if calls in fail_at:
    sys.stderr.write("synthetic OCR failure")
    sys.exit(int(os.environ.get("FAKE_OCR_EXIT", "3")))
outputs = json.loads(os.environ.get("FAKE_OCR_OUTPUTS", "[]"))
sys.stdout.write(outputs[calls] if calls < len(outputs) else "")
"""


@pytest.fixture(autouse=True)
def _isolated_ocr_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("PATH", "")
    for name in OCR_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    ocr_tmp = tmp_path / "ocr-tmp"
    ocr_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(ocr_tmp))
    yield ocr_tmp
    assert not list(ocr_tmp.glob("smart3w-ocr-*"))


def _fake_ocr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outputs: list[str],
    *,
    sleep: float | None = None,
    fail_at: list[int] | None = None,
    exit_code: int = 3,
    script_dir: Path | None = None,
    script_name: str = "fake_ocr.py",
    set_env: bool = True,
) -> tuple[Path, Path, Path]:
    directory = script_dir or tmp_path
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / script_name
    script.write_text(FAKE_OCR_SCRIPT, encoding="utf-8")
    record = tmp_path / "ocr-record.jsonl"
    state = tmp_path / "ocr-state.txt"
    monkeypatch.setenv("FAKE_OCR_RECORD", str(record))
    monkeypatch.setenv("FAKE_OCR_STATE", str(state))
    monkeypatch.setenv("FAKE_OCR_OUTPUTS", json.dumps(outputs))
    if sleep is not None:
        monkeypatch.setenv("FAKE_OCR_SLEEP", str(sleep))
    if fail_at is not None:
        monkeypatch.setenv("FAKE_OCR_FAIL_AT", json.dumps(fail_at))
    monkeypatch.setenv("FAKE_OCR_EXIT", str(exit_code))
    if set_env:
        monkeypatch.setenv("SMART3W_TESSERACT_CMD", str(script))
    return script, record, state


def _ocr_records(record: Path) -> list[dict[str, Any]]:
    if not record.exists():
        return []
    return [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines() if line]


def _write_text_pdf(path: Path, page_texts: list[str]) -> None:
    from pypdf import PageObject, PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    for text in page_texts:
        page = PageObject.create_blank_page(width=400, height=300)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        stream = DecodedStreamObject()
        stream.set_data(("BT /F1 12 Tf 20 250 Td (" + text + ") Tj ET").encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
        writer.add_page(page)
    with path.open("wb") as handle:
        writer.write(handle)


def _write_image_pdf(path: Path, pages: int = 1, size: tuple[int, int] = (100, 100)) -> None:
    from PIL import Image

    images = [Image.new("RGB", size, "white") for _ in range(pages)]
    images[0].save(path, "PDF", save_all=True, append_images=images[1:])


def _write_mixed_pdf(path: Path, *, text_pages: list[str], scan_pages: int) -> None:
    """按 文本1、扫描页…、其余文本页 的顺序拼接真实 PDF 页。"""
    from pypdf import PdfReader, PdfWriter

    text_pdf = path.with_name(path.stem + "-text.pdf")
    scan_pdf = path.with_name(path.stem + "-scan.pdf")
    _write_text_pdf(text_pdf, text_pages)
    _write_image_pdf(scan_pdf, scan_pages)
    writer = PdfWriter()
    text_reader = PdfReader(str(text_pdf))
    scan_reader = PdfReader(str(scan_pdf))
    writer.add_page(text_reader.pages[0])
    for page in scan_reader.pages:
        writer.add_page(page)
    for page in text_reader.pages[1:]:
        writer.add_page(page)
    with path.open("wb") as handle:
        writer.write(handle)


def _instantiate_rich_docx(path: Path) -> None:
    from docx import Document
    from docx.enum.section import WD_SECTION
    from docx.enum.style import WD_STYLE_TYPE
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    document = Document()
    document.add_heading("Quarterly Report", level=1)
    link_para = document.add_paragraph("Read the ")
    rid = link_para.part.relate_to("https://example.com/report", RT.HYPERLINK, is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), rid)
    link_run = OxmlElement("w:r")
    link_text = OxmlElement("w:t")
    link_text.text = "Example Link"
    link_run.append(link_text)
    hyperlink.append(link_run)
    link_para._p.append(hyperlink)

    document.add_paragraph("Alpha bullet", style="List Bullet")
    document.add_paragraph("Nested bullet", style="List Bullet 2")
    document.add_paragraph("First numbered", style="List Number")
    document.add_paragraph("Second numbered", style="List Number")
    document.styles.add_style("Code Block", WD_STYLE_TYPE.PARAGRAPH)
    code_para = document.add_paragraph(style="Code Block")
    code_para.add_run("def demo():\n" + "    return 7")

    comment_para = document.add_paragraph("Reviewed claim ")
    comment_run = comment_para.add_run("needs citation")
    document.add_comment([comment_run], text="Verify the source", author="Reviewer One")

    note_para = document.add_paragraph("Claims with notes")
    note_run = note_para.add_run(" see footnote")
    footnote_ref = OxmlElement("w:footnoteReference")
    footnote_ref.set(qn("w:id"), "2")
    note_run._r.append(footnote_ref)
    endnote_run = note_para.add_run(" and endnote")
    endnote_ref = OxmlElement("w:endnoteReference")
    endnote_ref.set(qn("w:id"), "3")
    endnote_run._r.append(endnote_ref)

    document.sections[0].header.paragraphs[0].text = "Confidential Header"
    document.sections[0].footer.paragraphs[0].text = "Shared Footer"
    second_section = document.add_section(WD_SECTION.NEW_PAGE)
    second_section.header.is_linked_to_previous = False
    second_section.header.paragraphs[0].text = "Second Header"
    document.add_section(WD_SECTION.NEW_PAGE)
    document.sections[2].header.paragraphs[0].text = "Second Header"
    document.sections[2].footer.paragraphs[0].text = "Shared Footer"
    document.save(str(path))

    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    footnotes_xml = (
        '<w:footnotes xmlns:w="' + w_ns + '">'
        '<w:footnote w:id="2"><w:p><w:r><w:t>Footnote body text</w:t></w:r></w:p></w:footnote>'
        "</w:footnotes>"
    )
    endnotes_xml = (
        '<w:endnotes xmlns:w="' + w_ns + '">'
        '<w:endnote w:id="3"><w:p><w:r><w:t>Endnote body text</w:t></w:r></w:p></w:endnote>'
        "</w:endnotes>"
    )
    _inject_docx_notes(path, footnotes_xml, endnotes_xml)


def _inject_docx_notes(path: Path, footnotes_xml: str, endnotes_xml: str) -> None:
    import xml.etree.ElementTree as ET

    with zipfile.ZipFile(path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    members["word/footnotes.xml"] = footnotes_xml.encode("utf-8")
    members["word/endnotes.xml"] = endnotes_xml.encode("utf-8")

    rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    ET.register_namespace("", rel_ns)
    rels_name = "word/_rels/document.xml.rels"
    rels_root = ET.fromstring(members[rels_name])
    existing_ids = {rel.get("Id") for rel in rels_root.findall("{" + rel_ns + "}Relationship")}
    for rid, rel_type, target in (
        (
            "rIdFootnotesInjected",
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes",
            "footnotes.xml",
        ),
        (
            "rIdEndnotesInjected",
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/endnotes",
            "endnotes.xml",
        ),
    ):
        if rid not in existing_ids:
            ET.SubElement(
                rels_root,
                "{" + rel_ns + "}Relationship",
                {"Id": rid, "Type": rel_type, "Target": target},
            )
    members[rels_name] = ET.tostring(rels_root, encoding="utf-8", xml_declaration=True)

    ct_ns = "http://schemas.openxmlformats.org/package/2006/content-types"
    ET.register_namespace("", ct_ns)
    ct_root = ET.fromstring(members["[Content_Types].xml"])
    existing_parts = {
        item.get("PartName") for item in ct_root.findall("{" + ct_ns + "}Override")
    }
    for part_name, content_type in (
        (
            "/word/footnotes.xml",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml",
        ),
        (
            "/word/endnotes.xml",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.endnotes+xml",
        ),
    ):
        if part_name not in existing_parts:
            ET.SubElement(
                ct_root,
                "{" + ct_ns + "}Override",
                {"PartName": part_name, "ContentType": content_type},
            )
    members["[Content_Types].xml"] = ET.tostring(ct_root, encoding="utf-8", xml_declaration=True)

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)


# ----------------------------- OCR 测试 -----------------------------


def test_ocr_scans_page_order_empty_and_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "scanned.pdf"
    _write_image_pdf(pdf, pages=3)
    _script, record, _state = _fake_ocr(
        tmp_path, monkeypatch, ["First scanned page text", "", "Third scanned page text"]
    )
    result = extract_document_file(pdf)
    assert result["kind"] == "pdf"
    assert result["pages"] == 3
    assert result["markdown"] == "First scanned page text\n\nThird scanned page text"
    assert result["ocr_available"] is True
    assert result["ocr_attempted"] == 3
    assert result["ocr_pages"] == 2
    assert result["ocr_failed"] == 0
    assert result["ocr_skipped"] == 0
    assert result["ocr_empty"] == 1
    assert "ocr_errors" not in result
    records = _ocr_records(record)
    assert len(records) == 3
    for item in records:
        assert item["argv"][1:] == ["stdout", "-l", "eng"]
        assert item["format"] == "PNG"
        assert "image_error" not in item
        assert not Path(item["argv"][0]).exists()


def test_ocr_mixed_pdf_keeps_text_and_ocr_in_page_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "mixed.pdf"
    text_one = "Visible text page with enough words to skip OCR."
    text_two = "Second visible page also has enough words."
    _write_mixed_pdf(pdf, text_pages=[text_one, text_two], scan_pages=1)
    _script, record, _state = _fake_ocr(tmp_path, monkeypatch, ["OCR scan page content"])
    result = extract_document_file(pdf)
    assert result["pages"] == 3
    assert result["markdown"] == text_one + "\n\nOCR scan page content\n\n" + text_two
    assert result["ocr_attempted"] == 1
    assert result["ocr_pages"] == 1
    assert result["ocr_skipped"] == 0
    assert len(_ocr_records(record)) == 1


def test_ocr_merges_low_text_page_without_duplicate_substrings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "short-text.pdf"
    _write_text_pdf(pdf, ["Confidential", "Scanned"])
    _script, _record, _state = _fake_ocr(
        tmp_path, monkeypatch, ["Confidential Report", "Scanned page details"]
    )
    result = extract_document_file(pdf)
    assert result["markdown"].split("\n\n") == ["Confidential Report", "Scanned page details"]
    assert result["markdown"].count("Confidential") == 1
    assert result["ocr_pages"] == 2
    assert result["ocr_attempted"] == 2


def test_ocr_disabled_and_missing_engine_keep_existing_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "mixed.pdf"
    text_one = "Visible text page with enough words to skip OCR."
    text_two = "Second visible page also has enough words."
    _write_mixed_pdf(pdf, text_pages=[text_one, text_two], scan_pages=1)
    monkeypatch.setattr(smart3w_document, "_extract_with_rust", lambda kind, path: None)

    missing = extract_document_file(pdf)
    assert missing["markdown"] == text_one + "\n\n" + text_two
    assert missing["pages"] == 3
    assert missing["ocr_available"] is False
    assert missing["ocr_skipped"] == 1
    assert missing["ocr_attempted"] == 0
    assert missing["ocr_pages"] == 0
    assert missing["ocr_failed"] == 0

    script, record, _state = _fake_ocr(
        tmp_path, monkeypatch, ["Should never be used"], script_name="disabled_ocr.py"
    )
    assert script.exists()
    monkeypatch.setenv("SMART3W_OCR_ENABLED", "0")
    disabled = extract_document_file(pdf)
    assert disabled["markdown"] == text_one + "\n\n" + text_two
    assert disabled["ocr_attempted"] == 0
    assert disabled["ocr_skipped"] == 1
    assert disabled["ocr_available"] is True
    assert _ocr_records(record) == []

    scan_only = tmp_path / "scan-only.pdf"
    _write_image_pdf(scan_only, pages=1)
    monkeypatch.delenv("SMART3W_OCR_ENABLED", raising=False)
    monkeypatch.delenv("SMART3W_TESSERACT_CMD", raising=False)
    with pytest.raises(DocumentError, match="OCR"):
        extract_document_file(scan_only)

    # 没有 OCR 引擎时仍保留既有 Rust 优先路径
    rust_calls: list[str] = []

    def fake_rust(kind: str, path: Path) -> tuple[str, dict[str, Any]]:
        rust_calls.append(kind)
        return "RUST PDF", {"pages": 3}

    monkeypatch.setattr(smart3w_document, "_extract_with_rust", fake_rust)
    rust_result = extract_document_file(pdf)
    assert rust_calls == ["pdf"]
    assert rust_result["markdown"] == "RUST PDF"


def test_ocr_missing_engine_report_metadata_on_low_text_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "short.pdf"
    _write_text_pdf(pdf, ["Confidential"])
    monkeypatch.setattr(smart3w_document, "_extract_with_rust", lambda kind, path: None)
    result = extract_document_file(pdf)
    assert result["markdown"] == "Confidential"
    assert result["ocr_available"] is False
    assert result["ocr_skipped"] == 1
    assert result["ocr_attempted"] == 0


def test_ocr_single_page_failure_preserves_other_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "scanned.pdf"
    _write_image_pdf(pdf, pages=3)
    _script, _record, _state = _fake_ocr(
        tmp_path,
        monkeypatch,
        ["Page one OCR result", "", "Page three OCR result"],
        fail_at=[1],
    )
    result = extract_document_file(pdf)
    assert result["markdown"] == "Page one OCR result\n\nPage three OCR result"
    assert result["ocr_attempted"] == 3
    assert result["ocr_pages"] == 2
    assert result["ocr_failed"] == 1
    assert result["ocr_skipped"] == 0
    assert any("第 2 页" in item and "退出码 3" in item for item in result["ocr_errors"])


def test_ocr_timeout_is_bounded_and_keeps_existing_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "mixed.pdf"
    text_one = "Visible text page with enough words to skip OCR."
    text_two = "Second visible page also has enough words."
    _write_mixed_pdf(pdf, text_pages=[text_one, text_two], scan_pages=1)
    _fake_ocr(tmp_path, monkeypatch, [], sleep=10)
    monkeypatch.setenv("SMART3W_OCR_PAGE_TIMEOUT", "0.2")
    started = time.monotonic()
    result = extract_document_file(pdf)
    elapsed = time.monotonic() - started
    assert elapsed < 5
    assert result["markdown"] == text_one + "\n\n" + text_two
    assert result["ocr_attempted"] == 1
    assert result["ocr_pages"] == 0
    assert result["ocr_failed"] == 1
    assert any("超时" in item for item in result["ocr_errors"])


def test_ocr_page_limit_skips_extra_low_text_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "scanned.pdf"
    _write_image_pdf(pdf, pages=3)
    _script, record, _state = _fake_ocr(
        tmp_path, monkeypatch, ["Scan one", "Scan two", "Scan three"]
    )
    monkeypatch.setenv("SMART3W_OCR_MAX_PAGES", "2")
    result = extract_document_file(pdf)
    assert result["markdown"] == "Scan one\n\nScan two"
    assert result["ocr_attempted"] == 2
    assert result["ocr_pages"] == 2
    assert result["ocr_skipped"] == 1
    assert len(_ocr_records(record)) == 2


def test_ocr_rust_fast_path_cannot_bypass_scan_ocr_and_env_is_forwarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "mixed.pdf"
    text_page = "Visible text page with enough words to skip OCR."
    _write_mixed_pdf(pdf, text_pages=[text_page], scan_pages=1)
    script_dir = tmp_path / "fake ocr dir"
    _script, record, _state = _fake_ocr(
        tmp_path,
        monkeypatch,
        ["OCR bypassed Rust page"],
        script_dir=script_dir,
        script_name="my tesseract.py",
    )
    rust_calls: list[str] = []

    def fake_rust(kind: str, path: Path) -> tuple[str, dict[str, Any]]:
        rust_calls.append(kind)
        return "ONLY RUST TEXT", {"pages": 1}

    monkeypatch.setattr(smart3w_document, "_extract_with_rust", fake_rust)
    monkeypatch.setenv("SMART3W_OCR_LANG", "chi_sim+eng")
    monkeypatch.setenv("SMART3W_OCR_RENDER_DPI", "144")
    result = extract_document_file(pdf)
    assert rust_calls == []
    assert result["markdown"] == text_page + "\n\nOCR bypassed Rust page"
    records = _ocr_records(record)
    assert len(records) == 1
    assert records[0]["argv"][1:] == ["stdout", "-l", "chi_sim+eng"]
    assert records[0]["format"] == "PNG"
    assert records[0]["size"] == [200, 200]


def test_ocr_discovers_tesseract_on_path_and_rejects_shell_strings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "scanned.pdf"
    _write_image_pdf(pdf, pages=1)
    script, record, _state = _fake_ocr(
        tmp_path, monkeypatch, ["From path OCR"], script_name="tesseract.py", set_env=False
    )
    original_which = smart3w_document.shutil.which

    def fake_which(name: str) -> str | None:
        if name == "tesseract":
            return str(script)
        return original_which(name)

    monkeypatch.setattr(smart3w_document.shutil, "which", fake_which)
    result = extract_document_file(pdf)
    assert result["markdown"] == "From path OCR"
    assert len(_ocr_records(record)) == 1

    marker = tmp_path / "injected.txt"
    monkeypatch.setenv(
        "SMART3W_TESSERACT_CMD",
        str(script) + " && echo injected > " + str(marker),
    )
    with pytest.raises(DocumentError, match="OCR"):
        extract_document_file(pdf)
    assert not marker.exists()
    assert len(_ocr_records(record)) == 1


def test_ocr_temp_dir_failure_keeps_existing_text_and_reports_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "mixed.pdf"
    text_one = "Visible text page with enough words to skip OCR."
    text_two = "Second visible page also has enough words."
    _write_mixed_pdf(pdf, text_pages=[text_one, text_two], scan_pages=1)
    _script, record, _state = _fake_ocr(tmp_path, monkeypatch, ["Unused OCR text"])

    def fail_mkdtemp(*args: Any, **kwargs: Any) -> str:
        raise OSError("temp denied")

    monkeypatch.setattr(smart3w_document.tempfile, "mkdtemp", fail_mkdtemp)
    result = extract_document_file(pdf)
    assert result["markdown"] == text_one + "\n\n" + text_two
    assert result["ocr_attempted"] == 0
    assert result["ocr_pages"] == 0
    assert result["ocr_failed"] == 0
    assert result["ocr_skipped"] == 1
    assert any("临时目录创建失败" in item for item in result["ocr_errors"])
    assert _ocr_records(record) == []


def test_ocr_scan_only_failure_reports_clear_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "scan-only.pdf"
    _write_image_pdf(pdf, pages=1)
    _fake_ocr(tmp_path, monkeypatch, [], fail_at=[0])
    with pytest.raises(DocumentError, match="OCR") as excinfo:
        extract_document_file(pdf)
    message = str(excinfo.value)
    assert "需要 OCR" in message
    assert "第 1 页" in message and "退出码 3" in message


def test_ocr_windows_cmd_wrapper_with_spaces_in_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    if os.name != "nt":
        pytest.skip("Windows .cmd wrapper test")
    pdf = tmp_path / "scanned.pdf"
    _write_image_pdf(pdf, pages=1)
    script_dir = tmp_path / "fake cmd dir"
    script_dir.mkdir()
    script = script_dir / "fake tesseract.cmd"
    script.write_text("@echo off\r\necho CMD OCR page\r\n", encoding="ascii")
    monkeypatch.setenv("SMART3W_TESSERACT_CMD", str(script))
    result = extract_document_file(pdf)
    assert result["markdown"] == "CMD OCR page"
    assert result["ocr_attempted"] == 1
    assert result["ocr_pages"] == 1


# ----------------------------- DOCX 测试 -----------------------------


def test_docx_hyperlinks_lists_and_code_blocks(tmp_path: Path) -> None:
    from docx import Document
    from docx.enum.style import WD_STYLE_TYPE

    path = tmp_path / "structure.docx"
    document = Document()
    document.add_heading("Document Title", level=1)
    paragraph = document.add_paragraph("Before ")
    paragraph.add_run("plain text")
    # 真实外部超链接关系
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    rid = paragraph.part.relate_to("https://example.com/docs?a=1", RT.HYPERLINK, is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), rid)
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "Example Link"
    run.append(text)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)

    document.add_paragraph("Bullet item", style="List Bullet")
    document.add_paragraph("Nested bullet item", style="List Bullet 2")
    document.add_paragraph("First numbered", style="List Number")
    document.add_paragraph("Second numbered", style="List Number")
    document.styles.add_style("Code Block", WD_STYLE_TYPE.PARAGRAPH)
    code_para = document.add_paragraph(style="Code Block")
    code_para.add_run("def add(a, b):\n" + "    return a + b")
    mono_para = document.add_paragraph()
    mono_run = mono_para.add_run("x <- 1")
    mono_run.font.name = "Consolas"
    document.save(str(path))

    result = extract_document_file(path)
    markdown = result["markdown"]
    assert "# Document Title" in markdown
    assert "[Example Link](https://example.com/docs?a=1)" in markdown
    assert markdown.count("Example Link") == 1
    assert "- Bullet item" in markdown
    assert "  - Nested bullet item" in markdown
    assert "1. First numbered" in markdown
    assert "2. Second numbered" in markdown
    assert (BT * 3) + "\ndef add(a, b):\n    return a + b\n" + (BT * 3) in markdown
    assert (BT * 3) + "\nx <- 1\n" + (BT * 3) in markdown
    assert result["headings"] == 1
    assert result["hyperlinks"] == 1
    assert result["lists"] == 4
    assert result["code_blocks"] == 2
    assert result["tables"] == 0


def test_docx_headers_footers_comments_and_notes(tmp_path: Path) -> None:
    path = tmp_path / "annotations.docx"
    _instantiate_rich_docx(path)
    result = extract_document_file(path)
    markdown = result["markdown"]
    assert "## Header" in markdown
    assert "## Footer" in markdown
    assert markdown.count("Confidential Header") == 1
    assert markdown.count("Second Header") == 1
    assert markdown.count("Shared Footer") == 1
    assert result["headers"] == 2
    assert result["footers"] == 1
    assert result["sections"] == 3
    assert "[^comment0]" in markdown
    assert "[^comment0]: Verify the source" in markdown
    assert "Reviewer One" in markdown
    assert "Reviewed claim needs citation" in markdown
    assert "[^fn2]" in markdown
    assert "[^fn2]: Footnote body text" in markdown
    assert "[^en3]" in markdown
    assert "[^en3]: Endnote body text" in markdown
    assert result["comments"] == 1
    assert result["footnotes"] == 1
    assert result["endnotes"] == 1
    assert result["paragraphs"] >= 6


def test_docx_merged_table_cells_are_not_duplicated(tmp_path: Path) -> None:
    from docx import Document

    path = tmp_path / "merged.docx"
    document = Document()
    title = document.add_paragraph("Merged table")
    table = document.add_table(rows=3, cols=3)
    table.cell(0, 0).text = "Left Header"
    table.cell(0, 1).text = "Right Header"
    table.cell(1, 0).text = "A1"
    table.cell(1, 1).text = "B1"
    table.cell(1, 2).text = "C1"
    table.cell(2, 0).text = "A2"
    table.cell(2, 1).text = "B2"
    table.cell(2, 2).text = "C2"
    merged = table.cell(0, 0).merge(table.cell(0, 1))
    merged.text = "Merged Header"
    vertical = table.cell(1, 2).merge(table.cell(2, 2))
    vertical.text = "Vertical Merge"
    document.save(str(path))

    result = extract_document_file(path)
    markdown = result["markdown"]
    assert "| Merged Header |  |  |" in markdown
    assert "| A1 | B1 | Vertical Merge |" in markdown
    assert "| A2 | B2 | ↑ |" in markdown
    assert markdown.count("Merged Header") == 1
    assert markdown.count("Vertical Merge") == 1
    assert result["merged_cells"] >= 2
    assert result["tables"] == 1
    # 避免未使用变量告警
    assert title.text == "Merged table"
