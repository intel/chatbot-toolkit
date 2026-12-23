# Copyright (C) 2024-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from comps.text_extractor.utils.file_loaders.load_csv import LoadCsv
from comps.text_extractor.utils.file_loaders.load_adoc import LoadAsciiDoc
from comps.text_extractor.utils.file_loaders.load_doc import LoadDoc
from comps.text_extractor.utils.file_loaders.load_html import LoadHtml
from comps.text_extractor.utils.file_loaders.load_json import LoadJson
from comps.text_extractor.utils.file_loaders import load_pdf
from comps.text_extractor.utils.file_loaders.load_pdf import LoadPdf, _box_repeats, _collect_repeated_lines, _normalize_line
from comps.text_extractor.utils.file_loaders.load_ppt import LoadPpt
from comps.text_extractor.utils.file_loaders.load_txt import LoadTxt
from comps.text_extractor.utils.file_loaders.load_md import LoadMd
from comps.text_extractor.utils.file_loaders.load_xls import LoadXls
from comps.text_extractor.utils.file_loaders.load_xml import LoadXml
from comps.text_extractor.utils.file_loaders.load_yaml import LoadYaml
from comps.text_extractor.utils.file_loaders.load_with_markitdown import LoadWithMarkitdown
from comps.text_extractor.utils.file_loaders.load_image import LoadImage
import os
import pymupdf
import pytest
from types import SimpleNamespace

def abs_file_path(file_name, directory='dataprep_upload'):
    file_path = f'../../e2e/files/{directory}/'
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), file_path, file_name)

def test_adoc_loader():
    file_name = 'test_dataprep.adoc'
    loader = LoadAsciiDoc(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

@pytest.mark.parametrize("loader_cls", [LoadAsciiDoc, LoadWithMarkitdown])
def test_adoc_include_does_not_read_local_files(tmp_path, loader_cls):
    secret = tmp_path / "secret.txt"
    secret.write_text("SecretMarker7f3a")
    upload_dir = tmp_path / "upload"
    upload_dir.mkdir()
    adoc = upload_dir / "include.adoc"
    adoc.write_text(f"= Include test\n\nBefore include.\n\ninclude::{secret}[]\n\ninclude::../secret.txt[]\n\nAfter include.\n")

    text = loader_cls(str(adoc)).extract_text()

    assert "SecretMarker7f3a" not in text
    assert "Before include." in text
    assert "After include." in text

def test_csv_loader():
    file_name = 'test_dataprep.csv'
    loader = LoadCsv(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_doc_loader():
    file_name = 'test_dataprep_convert.doc'
    loader = LoadDoc(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_docx_loader():
    file_name = 'test_dataprep.docx'
    loader = LoadDoc(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_html_loader():
    file_name = 'test_dataprep.html'
    loader = LoadHtml(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_json_loader():
    file_name = 'test_dataprep.json'
    loader = LoadJson(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_jsonl_loader():
    file_name = 'test_dataprep.jsonl'
    loader = LoadJson(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_md_loader():
    file_name = 'test_dataprep.md'
    loader = LoadMd(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_pdf_loader():
    file_name = 'test_dataprep.pdf'
    loader = LoadPdf(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_ppt_loader():
    file_name = 'test_dataprep_convert.ppt'
    loader = LoadPpt(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_pptx_loader():
    file_name = 'story.pptx'
    file_path = '../../e2e/files/dataset_en/'

    loader = LoadPpt(os.path.join(os.path.dirname(__file__), file_path, file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_txt_loader():
    file_name = 'test_dataprep.txt'
    loader = LoadTxt(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_xls_loader():
    file_name = 'test_dataprep.xls'
    loader = LoadXls(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_xlsx_loader():
    file_name = 'test_dataprep.xlsx'
    loader = LoadXls(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_xml_loader():
    file_name = 'test_dataprep.xml'
    loader = LoadXml(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_yaml_loader():
    file_name = 'test_dataprep.yaml'
    loader = LoadYaml(abs_file_path(file_name))
    text = loader.extract_text()
    assert text is not None
    assert len(text) > 0

def test_load_with_markitdown():
    extensions = ['adoc', 'txt', 'json', 'jsonl', 'csv', 'xlsx', 'xls', 'html', 'md', 'xml', 'yaml']
    for extension in extensions:
        file_name = f'test_dataprep.{extension}'
        loader = LoadWithMarkitdown(abs_file_path(file_name))
        text = loader.extract_text()
        assert text is not None
        assert len(text) > 0

def test_utf8_encoding_beyond_4kb():
    """
    Test for encoding bug fix - special UTF-8 chars beyond first 4KB.

    Bug: markitdown detects charset from first 4KB only. When UTF-8 special chars
    (e.g., macramé) appear beyond 4KB in mostly-ASCII file, charset detection
    returns ASCII, then decode() throws UnicodeDecodeError.

    Without fix: UnicodeDecodeError: 'ascii' codec can't decode byte 0xc3
    With fix: Falls back to full-file charset detection, succeeds
    """
    import tempfile

    # Create file matching bug report: mostly ASCII with UTF-8 chars late in file
    content = "hello world test " * 1000  # ~18KB of ASCII
    content += "macramé café résumé naïve"  # UTF-8 chars beyond 4KB detection window
    content += " more data" * 5000  # More content

    with tempfile.NamedTemporaryFile(mode='w', suffix='.txt', delete=False, encoding='utf-8') as f:
        f.write(content)
        temp_path = f.name

    try:
        loader = LoadWithMarkitdown(temp_path)
        text = loader.extract_text()

        # Verify file processed without UnicodeDecodeError
        assert text is not None
        assert len(text) > 0

        # Verify special UTF-8 characters preserved
        assert "macramé" in text, "UTF-8 char é not found"
        assert "café" in text, "UTF-8 char é not found"
        assert "résumé" in text, "UTF-8 char é not found"
        assert "naïve" in text, "UTF-8 char ï not found"
    finally:
        os.unlink(temp_path)

def test_pdf_loader_keeps_header_when_page_has_no_other_text():
    # The layout model classifies this file's single line, at the top of the page, as a page header.
    text = LoadPdf(abs_file_path('extract_text_test_text_only.pdf', 'extract_text/pdf')).extract_text()
    assert "This is simple text in a pdf file." in text

def test_pdf_loader_still_drops_footers_next_to_body_text():
    text = LoadPdf(abs_file_path('extract_text_test_complex.pdf', 'extract_text/pdf')).extract_text().lower()
    assert "pppaaagggeee" not in text

_BODY = ("Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod tempor incididunt ut labore "
         "et dolore magna aliqua. Ut enim ad minim veniam, quis nostrud exercitation ullamco laboris. ") * 3

def _make_pdf(path, pages, running_header=None):
    doc = pymupdf.open()
    for first_line in pages:
        page = doc.new_page()
        if running_header:
            page.insert_textbox(pymupdf.Rect(72, 30, 540, 50), running_header, fontsize=8)
        page.insert_textbox(pymupdf.Rect(72, 60, 540, 112), first_line, fontsize=12)
        page.insert_textbox(pymupdf.Rect(72, 110, 540, 400), _BODY, fontsize=11)
    doc.save(str(path))
    return str(path)

_FIRST_LINES = ["Annual Safety Review 2026", "Results of the second audit were mixed.", "Appendix: data sources",
                "The plant reopened in March.", "Conclusions"]

def test_pdf_loader_keeps_title_next_to_body_text(tmp_path):
    # pymupdf-layout 1.28 classifies a title at the top of a page as a page header.
    text = LoadPdf(_make_pdf(tmp_path / "title.pdf", ["Annual Safety Review 2026"])).extract_text()
    assert "Annual Safety Review 2026" in text
    assert "Lorem ipsum" in text

def test_pdf_loader_keeps_first_lines_that_do_not_repeat(tmp_path):
    text = LoadPdf(_make_pdf(tmp_path / "first_lines.pdf", _FIRST_LINES)).extract_text()
    for line in _FIRST_LINES:
        assert line in text

def test_pdf_loader_drops_running_header_and_keeps_first_lines(tmp_path):
    path = _make_pdf(tmp_path / "running_header.pdf", _FIRST_LINES, running_header="ACME Corp - internal")
    text = LoadPdf(path).extract_text()
    assert "ACME Corp" not in text
    for line in _FIRST_LINES:
        assert line in text

def test_repeated_lines_mask_page_numbers():
    doc = pymupdf.open()
    for i, unique in enumerate(["first page", "second page"]):
        page = doc.new_page()
        page.insert_text((72, 72), unique)
        page.insert_text((72, 800), f"Page {i + 1}")
    assert _collect_repeated_lines(doc) == frozenset({"page#"})

def test_box_repeats_ignores_where_spans_split():
    repeated = frozenset({_normalize_line("Intel® Chatbot Toolkit - User Guide | Page 1")})
    box = SimpleNamespace(textlines=[{"spans": [{"text": "Intel"}, {"text": "®"}, {"text": " Chatbot Toolkit - User Guide | Page 7 "}]}])
    assert _box_repeats(box, repeated)

def test_box_repeats_when_header_parts_are_separate_lines():
    # page.get_text() splits a left and a right header part into two lines; the layout model keeps one.
    repeated = frozenset({_normalize_line("ACME Corp - Guide"), _normalize_line("Page 1")})
    box = SimpleNamespace(textlines=[{"spans": [{"text": "ACME Corp - Guide"}, {"text": "Page 7"}]}])
    assert _box_repeats(box, repeated)
    title = SimpleNamespace(textlines=[{"spans": [{"text": "ACME Corp - Annual Report"}]}])
    assert not _box_repeats(title, repeated)

def test_headers_from_ocr_are_dropped_even_if_they_do_not_repeat(monkeypatch):
    # A scanned page's headers come from OCR, which the repeat check can't see, so all of them are dropped.
    def render(textlines, ignore_code=False):
        return "Scanned header\n"

    header = SimpleNamespace(boxclass="page-header", textlines=[{"spans": [{"text": "Scanned header"}]}],
                             x0=0, y0=0, x1=100, y1=20)
    monkeypatch.setattr(load_pdf.pymupdf4llm_dl, "create_list_item_levels", lambda boxes: {})
    monkeypatch.setattr(load_pdf.pymupdf4llm_dl, "text_to_text", render)
    doc = pymupdf.open()
    doc.new_page()
    for full_ocred, expected in ((True, ""), (False, "Scanned header\n")):
        parsed = SimpleNamespace(pages=[SimpleNamespace(full_ocred=full_ocred, boxes=[header])])
        monkeypatch.setattr(load_pdf.pymupdf4llm_dl, "parse_document", lambda *args, **kwargs: parsed)
        assert load_pdf._parse_to_text(doc, 0, header=False, footer=False, repeated_lines=frozenset()) == expected

def test_repeated_lines_none_when_file_is_gone(tmp_path):
    path = _make_pdf(tmp_path / "gone.pdf", _FIRST_LINES[:1])
    with pymupdf.open(path) as doc:
        os.unlink(path)
        assert load_pdf._repeated_lines(doc) is None

def test_load_image_clean_ocr_noise():
    """Verify that _clean_ocr_text filters out OCR noise from diagram/image regions (Issue #76)."""
    loader = LoadImage.__new__(LoadImage)

    noise_samples = [
        "^~_ | \\ { } / ; : @ # 17",
        ";; -- _ . / | \\",
        "xkzpt 78/.. ;;;",
        "— - _ . : ; ~ ^ \" ' ",
        "|/\\;:~^",
        "i;I!| [ ] { }",
        "!@#$%^&*()",
        "b c d f g h j k",
        "I ^~| ;:",
        "@# 17 ;;--",
    ]
    for noise in noise_samples:
        assert loader._clean_ocr_text(noise) == ""

    valid_samples = [
        ("Power switch ... ^~| ;: @# 17 ;;-- |/\\;:~^ i;I!| xkzpt", "Power switch ..."),
        ("2024-01-15", "2024-01-15"),
        ("12345 67890", "12345 67890"),
        ("TV", "TV"),
        ("TV.", "TV."),
        ("(TV)", "(TV)"),
        ("Cena: 100 €", "Cena: 100 €"),
        ("Price: $50", "Price: $50"),
        ("Accuracy: ≥ 95 %", "Accuracy: ≥ 95 %"),
        ("Temp: 20 °C", "Temp: 20 °C"),
        ("Model B", "Model B"),
        ("support@intel.com", "support@intel.com"),
        ("x=5", "x=5"),
        ("https://intel.com", "https://intel.com"),
        ("Figure 1: Power switch", "Figure 1: Power switch"),
        ("Warning: 220V AC input", "Warning: 220V AC input"),
        ("Model XYZ-100", "Model XYZ-100"),
        ("Instrukcja obsługi", "Instrukcja obsługi"),
        ("START", "START"),
        ("Part #12345", "Part #12345"),
        ("USB 3.0 Port", "USB 3.0 Port"),
    ]
    for valid, expected in valid_samples:
        assert loader._clean_ocr_text(valid) == expected
