"""Extraction tests: field extraction, redaction, and OCR graceful degradation."""

from __future__ import annotations

import pytest

from finalsay.services import extraction
from finalsay.services.extraction import OcrUnavailable

SAMPLE = (
    "Office of the Registrar\n"
    "Attention: all first-year students\n"
    "The mid-term exam is postponed to 22 Sept 2024.\n"
    "Deadline: submit forms by 20 Sept 2024.\n"
    "Contact Dr. Jane Smith at jane.smith@northgate.edu or +1 415 555 2671.\n"
    "Roll number 21CS0456 must re-register.\n"
    "Name: Robert Brown\n"
)


def test_fields_extracted():
    result = extraction.extract(text=SAMPLE)
    fields = result.fields
    assert set(["issuer", "date", "deadline", "audience", "action"]).issubset(
        fields.keys()
    )
    # issuer picked up from the "Office of" marker.
    assert fields["issuer"][0] is not None
    # a date is recognized.
    assert fields["date"][0] is not None
    # action clause mentions the postponement.
    assert "postpon" in (fields["action"][0] or "").lower()
    # confidences are in [0, 1].
    for value, conf in fields.values():
        assert 0.0 <= conf <= 1.0


def test_dotted_ocr_deadlines_keep_the_full_date_in_extracted_fields():
    fields = extraction.extract_fields(
        "Last date for filing up of Examination Form is extended upto "
        "(Without late fee) 15.07.2026 (till 11:59 pm).\n"
        "With late fee, 22.07.2028 (till 11:59 pm)."
    )
    assert fields["date"][0] == "15.07.2026"
    assert fields["deadline"][0] == "15.07.2026"


def test_body_text_does_not_get_misidentified_as_issuer():
    fields = extraction.extract_fields(
        "The End-Semester Examinations will commence from 20 December 2026."
    )
    assert fields["issuer"] == (None, 0.0)


def test_explicit_issuer_marker_is_extracted():
    fields = extraction.extract_fields(
        "Issued by: Thapar Institute of Engineering and Technology\n"
        "Examinations will commence from 20 December 2026."
    )
    assert fields["issuer"][0] == "Thapar Institute of Engineering and Technology"


def test_redaction_masks_pii():
    redacted = extraction.redact(SAMPLE)
    # Email removed.
    assert "jane.smith@northgate.edu" not in redacted
    assert "[REDACTED_EMAIL]" in redacted
    # Phone removed.
    assert "555 2671" not in redacted
    assert "[REDACTED_PHONE]" in redacted
    # Roll number removed.
    assert "21CS0456" not in redacted
    assert "[REDACTED_ID]" in redacted
    # Names removed.
    assert "Jane Smith" not in redacted
    assert "Robert Brown" not in redacted
    assert "[REDACTED_NAME]" in redacted


def test_redaction_preserves_dates_academic_years_and_times():
    text = (
        "Autumn 2026-2027; date 12 October 2026; ISO date 2026-10-12; "
        "event 12/10/2026 at 10:00. Office phone: 0175-2393022."
    )
    redacted = extraction.redact(text)
    assert "2026-2027" in redacted
    assert "12 October 2026" in redacted
    assert "2026-10-12" in redacted
    assert "12/10/2026" in redacted
    assert "10:00" in redacted
    assert "0175-2393022" not in redacted
    assert "[REDACTED_PHONE]" in redacted


def test_extract_returns_only_redacted_text():
    result = extraction.extract(text=SAMPLE)
    # The returned text must not contain any original PII.
    assert "jane.smith@northgate.edu" not in result.redacted_text
    assert "21CS0456" not in result.redacted_text
    assert "Robert Brown" not in result.redacted_text
    # Fields extracted from redacted text must not leak PII either.
    for value, _conf in result.fields.values():
        if value:
            assert "jane.smith@northgate.edu" not in value
            assert "21CS0456" not in value


def test_ocr_unavailable_raises_typed_error(monkeypatch):
    # Force "no tesseract engine available".
    monkeypatch.setattr(extraction, "_tesseract_available", lambda: None)
    with pytest.raises(OcrUnavailable):
        extraction.acquire_text(image_bytes=b"\x89PNG\r\n\x1a\n fake image bytes")


def test_pasted_text_path_works_without_ocr(monkeypatch):
    monkeypatch.setattr(extraction, "_tesseract_available", lambda: None)
    # Pasted text must work even when no OCR engine exists.
    result = extraction.extract(text="Exam on 15 Sept.")
    assert "15 Sept" in result.redacted_text


def test_extraction_repairs_lone_utf16_surrogates_and_preserves_unicode():
    result = extraction.extract(
        text="Exam notice 🎓 includes malformed PDF text: \ud83c"
    )

    assert "🎓" in result.redacted_text
    assert "\ufffd" in result.redacted_text
    assert "\ud83c" not in result.redacted_text


def test_blank_pdf_uses_ocr_fallback_when_available(monkeypatch):
    from io import BytesIO
    from pypdf import PdfWriter

    payload = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=300)
    writer.write(payload)
    monkeypatch.setattr(
        extraction,
        "_ocr_pdf",
        lambda _data: "Official examination notice with a revised examination date.",
    )

    assert extraction.text_from_pdf(payload.getvalue()).startswith("Official examination notice")


def test_extraction_masks_spaced_mobile_and_skips_date_phrase_as_issuer():
    result = extraction.extract(
        text="From 15 Sept 2026: End-semester examinations scheduled. Helpdesk 98765 43210."
    )
    assert "98765 43210" not in result.redacted_text
    assert "[REDACTED_PHONE]" in result.redacted_text
    issuer_value, _conf = result.fields["issuer"]
    assert issuer_value is None or "15 Sept" not in issuer_value


def test_extract_fields_prefers_printed_date_over_scraper_publication_date():
    result = extraction.extract(
        text=(
            "Issued by: Thapar University\n"
            "Publication date: 20/11/2026\n"
            "Date: 12 November 2026\n"
            "Hostel retention fee deadline is 25 November 2026."
        )
    )
    assert result.fields["date"][0] == "12 November 2026"
    assert result.fields["deadline"][0] == "25 November 2026"


def test_real_tesseract_ocr_and_hybrid_pdf_scan():
    import io
    import pytest
    from PIL import Image, ImageDraw, ImageFont

    if extraction._tesseract_available() is None:
        pytest.skip("Tesseract OCR binary not installed")

    def _render_notice_png(lines: list[str], *, rotate_deg: int = 0) -> bytes:
        img = Image.new("RGB", (900, 420), "white")
        draw = ImageDraw.Draw(img)
        font = ImageFont.load_default(size=28)
        y = 36
        for line in lines:
            draw.text((36, y), line, fill="black", font=font)
            y += 52
        if rotate_deg:
            img = img.rotate(rotate_deg, expand=True, fillcolor="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    rotated_png = _render_notice_png(
        [
            "OFFICIAL EXAMINATION NOTICE",
            "End Semester Examinations start 15 December 2026.",
            "Fee amount: Rs 5000 payable on portal.",
        ],
        rotate_deg=90,
    )
    ocr_text = extraction.text_from_image(rotated_png, timeout=20)
    lower = ocr_text.lower()
    assert "examination" in lower
    assert "15 december 2026" in lower
    assert "5000" in lower

    # Hybrid PDF: Page 1 has embedded cover text >= 120 chars; Page 2 is an embedded PNG scan.
    import pymupdf as fitz

    page2_png = _render_notice_png(
        [
            "Hostel Fee Extension Notice",
            "The last date for hostel fee payment is 28 December 2026.",
        ]
    )
    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_text(
        (72, 72),
        "Issued by: Office of Dean Student Affairs\n"
        "Subject: Hostel fee schedule cover sheet for all registered university students session 2026-27.",
    )
    p2 = doc.new_page()
    p2.insert_image(fitz.Rect(36, 36, 550, 320), stream=page2_png)
    pdf_bytes = doc.tobytes()
    doc.close()

    extracted = extraction.text_from_pdf(pdf_bytes)
    assert "cover sheet" in extracted.lower()
    assert "28 december 2026" in extracted.lower()


def test_ocr_pdf_page_map_respects_max_pages_and_budget(monkeypatch):
    from io import BytesIO
    import sys
    import types

    from pypdf import PdfWriter

    payload = BytesIO()
    writer = PdfWriter()
    for _ in range(5):
        writer.add_blank_page(width=300, height=300)
    writer.write(payload)

    ocr_calls = []

    class FakeRect:
        width = 300.0

    class FakePixmap:
        def tobytes(self, _fmt):
            from PIL import Image
            buf = BytesIO()
            Image.new("L", (40, 40), 255).save(buf, format="PNG")
            return buf.getvalue()

    class FakePage:
        rect = FakeRect()

        def get_pixmap(self, **_kw):
            return FakePixmap()

    class FakeDoc:
        def __len__(self):
            return 5

        def __getitem__(self, idx):
            return FakePage()

        def close(self):
            pass

    fake_fitz = types.SimpleNamespace(
        open=lambda **_kw: FakeDoc(),
        Matrix=lambda sx, sy: (sx, sy),
        csGRAY="GRAY",
    )
    monkeypatch.setattr(extraction, "_tesseract_available", lambda: "tesseract")
    monkeypatch.setitem(sys.modules, "pymupdf", fake_fitz)
    monkeypatch.setitem(sys.modules, "pytesseract", types.SimpleNamespace(pytesseract=types.SimpleNamespace()))
    monkeypatch.setattr(
        extraction,
        "_tesseract_image_to_string",
        lambda _img, _pt, **kw: (ocr_calls.append(kw), "Extracted circular page text with plenty of valid words.")[1],
    )

    text = extraction.text_from_pdf(payload.getvalue(), max_ocr_pages=2, fast_ocr=True)
    assert len(ocr_calls) == 2
    assert ocr_calls[0]["fast_pass"] is True
    assert "Extracted circular page text" in text
