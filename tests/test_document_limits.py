"""DOCX/PPTX 表格上限测试（P1-2）。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_document as doc  # noqa: E402


class _Cell:
    def __init__(self, text):
        self.text = text


class _Row:
    def __init__(self, texts):
        self.cells = [_Cell(text) for text in texts]


class _Table:
    def __init__(self, rows):
        self.rows = [_Row(row) for row in rows]


def test_table_rejects_too_many_rows(monkeypatch):
    monkeypatch.setenv("SMART3W_MAX_TABLE_ROWS", "2")
    with pytest.raises(doc.DocumentError, match="行数超过上限"):
        doc._table_to_markdown(_Table([["a"], ["b"], ["c"]]), kind="DOCX 表格")


def test_table_rejects_too_many_columns(monkeypatch):
    monkeypatch.setenv("SMART3W_MAX_TABLE_COLUMNS", "2")
    with pytest.raises(doc.DocumentError, match="列数超过上限"):
        doc._table_to_markdown(_Table([["a", "b", "c"]]), kind="PPTX 表格")


def test_table_rejects_too_many_cells(monkeypatch):
    monkeypatch.setenv("SMART3W_MAX_TABLE_CELLS", "3")
    with pytest.raises(doc.DocumentError, match="单元格数超过上限"):
        doc._table_to_markdown(_Table([["a", "b"], ["c", "d"]]))


def test_table_rejects_oversized_text(monkeypatch):
    monkeypatch.setenv("SMART3W_MAX_DOCUMENT_TEXT_BYTES", "4")
    with pytest.raises(doc.DocumentError, match="文本超过上限"):
        doc._table_to_markdown(_Table([["abcdefgh"]]))


def test_table_renders_within_limits():
    rendered = doc._table_to_markdown(_Table([["a", "b"], ["c", ""]]))
    assert rendered.splitlines()[0] == "| a | b |"
    assert rendered.splitlines()[2] == "| c |  |"
