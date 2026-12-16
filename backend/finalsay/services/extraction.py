"""Extraction (module 2, design.md section 5).

Pipeline: text acquisition (PDF via pypdf, image via pytesseract only when a
Tesseract binary is available, pasted text used directly) -> field extraction
(issuer, date, deadline, audience, action with per-field confidence) -> a
redaction pass that masks emails, phone numbers, roll/registration numbers and
name patterns.

GC-5 / R2.4: only redacted text and extracted fields are ever returned. This
module never returns or persists the unredacted original text.
"""

from __future__ import annotations

import functools
import io
import re
import shutil
import time
from dataclasses import dataclass, field

from finalsay.config import get_settings


class OcrUnavailable(RuntimeError):
    """Raised when image OCR is requested but no Tesseract engine is available.

    The API layer surfaces this as HTTP 422 asking the user to paste text
    instead (graceful degradation for R2.1).
    """


class InvalidDocumentError(ValueError):
    """Raised when an uploaded document is empty, corrupt, or unreadable."""


@dataclass
class ExtractionResult:
    """Result of the extraction pipeline.

    ``redacted_text`` is the only textual artifact that should be stored or
    returned to callers. ``fields`` maps each field name to a
    ``(value, confidence)`` tuple.
    """

    redacted_text: str
    fields: dict[str, tuple[str | None, float]] = field(default_factory=dict)

    def field_value(self, name: str) -> str | None:
        pair = self.fields.get(name)
        return pair[0] if pair else None


def normalize_unicode_text(text: str) -> str:
    """Repair lone UTF-16 surrogates while preserving valid supplementary text."""
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


# --- Redaction patterns (applied before storage, GC-5) ------------------------

_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_AADHAAR_RE = re.compile(
    r"(?i)(?:\b(?:aadhaar|aadhar|uid)\b[\s:#-]*)?\b\d{4}[\s-]\d{4}[\s-]\d{4}\b"
    r"|\b(?:aadhaar|aadhar|uid)\b[\s:#-]*\d{12}\b"
)
# Phone numbers: require explicit phone context (+91 / Tel / Mob / Helpline) or
# standard 10-digit Indian mobile / separated phone format, excluding amounts and circular refs.
_PHONE_CONTEXT_RE = re.compile(
    r"(?i)\b(?:ph(?:one)?|tel(?:ephone)?|mob(?:ile)?|contact|call|whatsapp|helpline|fax)"
    r"[\s.:#-]*(\+?\d[\d\s().-]{6,16}\d)\b"
)
_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+91[\s.-]?[6-9]\d{4}[\s.-]?\d{5}|[6-9]\d{4}[\s.-]?\d{5}|"
    r"\+\d{1,3}[\s.-]\(?\d{2,5}\)?[\s.-]\d{3,5}[\s.-]\d{3,5})(?!\w)"
)
_NON_PHONE_PREFIX_RE = re.compile(
    r"(?i)(?:rs\.?|inr|₹|ref(?:erence)?\s*(?:no|number)?|circular\s*(?:no|number)?|"
    r"memo\s*(?:no)?|order\s*(?:no)?|fee|amount|roll\s*(?:no)?)\s*[:.#-]*\s*$"
)
_ACADEMIC_YEAR_RE = re.compile(
    r"\b(?:19|20)\d{2}\s*[-–/]\s*(?:\d{2}|(?:19|20)\d{2})\b"
)
# Roll / registration numbers, e.g. 21CS0456 or 2021CSE0456.
_ROLL_RE = re.compile(r"\b\d{2,4}[A-Z]{2,4}\d{3,}\b")
# Honorific names: Mr./Ms./Mrs./Dr./Prof./Shri/Smt. + capitalized / initialed name parts.
_HONORIFIC_NAME_RE = re.compile(
    r"\b(?:Mr|Mrs|Ms|Dr|Prof|Shri|Smt)\.?\s+(?:[A-Z]\.\s*)*[A-Z][A-Za-z'.-]+(?:\s+(?:[A-Z]\.\s*|[A-Z][A-Za-z'.-]+)){0,3}"
)
_INSTITUTIONAL_NAME_ALLOWLIST_RE = re.compile(
    r"(?i)\b(?:ambedkar|hall|hostel|bhawan|bhavan|auditorium|library|block|centre|center|"
    r"institute|university|college|campus|registrar|dean|principal|director|controller|"
    r"vice\s+chancellor|chancellor|warden|chairperson)\b"
)
# "Name: John Doe" or Devanagari "नाम: ..." style labelled names.
_LABELLED_NAME_RE = re.compile(
    r"(?:\bName|नाम)\s*[:\-]\s*(?:(?:[A-Z]\.\s*)*[A-Z][A-Za-z'.-]+(?:\s+(?:[A-Z]\.\s*|[A-Z][A-Za-z'.-]+)){0,3}|[\u0900-\u097F]+(?:\s+[\u0900-\u097F]+){0,3})"
)

_EMAIL_MASK = "[REDACTED_EMAIL]"
_PHONE_MASK = "[REDACTED_PHONE]"
_ROLL_MASK = "[REDACTED_ID]"
_NAME_MASK = "[REDACTED_NAME]"
_PAN_MASK = "[REDACTED_PAN]"
_AADHAAR_MASK = "[REDACTED_AADHAAR]"


def looks_like_typed_claim(text: str | None, *, title: str | None = None) -> bool:
    """Distinguish concise 1-2 line typed claims from structured/multi-line notices."""
    body = text or ""
    if title or len(body) > 900 or body.count("\n") >= 2:
        return False
    if re.search(
        r"\b(?:notice|notification|circular|ref(?:erence)?\s*(?:no|number)|"
        r"issued by|university|registrar|subject:)\b|^\s*(?:date|dated)\s*:",
        body,
        re.IGNORECASE | re.MULTILINE,
    ):
        return False
    return bool(
        re.search(
            r"\b(?:deadline|due|payment|fee|exam|hostel|application|scholarship|"
            r"admission|class|registration|rumou?r|heard|says|said)\b",
            body,
            re.IGNORECASE,
        )
    )


def redact(text: str) -> str:
    """Mask personal data (emails, PAN, Aadhaar, phones, roll numbers, names) in ``text``.

    Order matters: emails, PAN, Aadhaar, and roll numbers are masked before phone
    numbers so broader phone patterns cannot partially consume them.
    """
    redacted = _EMAIL_RE.sub(_EMAIL_MASK, text)
    redacted = _PAN_RE.sub(_PAN_MASK, redacted)
    redacted = _AADHAAR_RE.sub(_AADHAAR_MASK, redacted)
    redacted = _ROLL_RE.sub(_ROLL_MASK, redacted)

    def _mask_honorific_name(match: re.Match[str]) -> str:
        val = match.group(0)
        if _INSTITUTIONAL_NAME_ALLOWLIST_RE.search(val):
            return val
        return _NAME_MASK

    redacted = _HONORIFIC_NAME_RE.sub(_mask_honorific_name, redacted)
    redacted = _LABELLED_NAME_RE.sub(f"Name: {_NAME_MASK}", redacted)

    def _mask_context_phone(match: re.Match[str]) -> str:
        full = match.group(0)
        num = match.group(1)
        digits = re.sub(r"\D", "", num)
        if len(digits) < 7 or _ACADEMIC_YEAR_RE.fullmatch(num.strip()):
            return full
        return full.replace(num, _PHONE_MASK)

    redacted = _PHONE_CONTEXT_RE.sub(_mask_context_phone, redacted)

    def _mask_phone(match: re.Match[str]) -> str:
        value = match.group(0)
        start, end = match.span()
        if _ACADEMIC_YEAR_RE.fullmatch(value.strip()):
            return value
        prefix = redacted[max(0, start - 32) : start]
        if _NON_PHONE_PREFIX_RE.search(prefix):
            return value
        if any(start < date.end() and end > date.start() for date in _DATE_RE.finditer(redacted)):
            return value
        digits = re.sub(r"\D", "", value)
        return _PHONE_MASK if len(digits) >= 10 else value

    redacted = _PHONE_RE.sub(_mask_phone, redacted)
    return redacted


# --- Text acquisition ---------------------------------------------------------

def _tesseract_available() -> str | None:
    """Return a usable tesseract command path, or None if no engine is present."""
    import os

    settings = get_settings()
    configured = settings.tesseract_cmd
    if configured and configured != "auto":
        return configured if shutil.which(configured) or _is_file(configured) else None
    which_cmd = shutil.which("tesseract")
    if which_cmd:
        return which_cmd
    for candidate in (
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
    ):
        if _is_file(candidate):
            return candidate
    return None


def _is_file(path: str) -> bool:
    import os

    return os.path.isfile(path)


_OCR_NON_TEXT_LANGS = {"osd", "equ", "snum"}


@functools.lru_cache(maxsize=4)
def _installed_tesseract_langs(cmd: str) -> frozenset[str]:
    """Inspect traineddata languages available for ``cmd`` once."""
    try:
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = cmd
        langs = {
            lang.strip()
            for lang in pytesseract.get_languages(config="")
            if lang and lang.strip() not in _OCR_NON_TEXT_LANGS
        }
        return frozenset(langs)
    except Exception:
        return frozenset()


def _resolve_tesseract_langs(cmd: str | None) -> str:
    """Intersect configured languages with installed models cleanly."""
    configured = [
        part.strip()
        for part in get_settings().tesseract_languages.split("+")
        if part.strip()
    ] or ["eng"]
    if not cmd:
        return "+".join(configured)
    installed = _installed_tesseract_langs(cmd)
    if not installed:
        return "+".join(configured)
    matched = [lang for lang in configured if lang in installed]
    if matched:
        return "+".join(matched)
    return "eng" if "eng" in installed else next(iter(sorted(installed)))


def _preprocess_image_for_ocr(image):  # noqa: ANN001
    """Normalize EXIF orientation, DPI scale, contrast, and margins for OCR."""
    from PIL import Image, ImageFilter, ImageOps

    img = ImageOps.exif_transpose(image)
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        img = Image.alpha_composite(background, rgba).convert("L")
    elif img.mode != "L":
        img = img.convert("L")

    width, height = img.size
    long_edge = max(width, height)
    if long_edge > 2400:
        scale = 2400.0 / long_edge
        img = img.resize(
            (max(1, round(width * scale)), max(1, round(height * scale))),
            Image.Resampling.LANCZOS,
        )
    elif 0 < long_edge < 2200:
        scale = min(3600.0 / long_edge, max(2200.0 / long_edge, 1800.0 / max(1, width)))
        if scale > 1.05:
            img = img.resize(
                (max(1, round(width * scale)), max(1, round(height * scale))),
                Image.Resampling.LANCZOS,
            )

    img = img.filter(ImageFilter.MedianFilter(size=3))
    img = ImageOps.autocontrast(img, cutoff=1)
    img = img.filter(ImageFilter.UnsharpMask(radius=1.2, percent=110, threshold=3))

    # Fast mild deskew (+/- 8 degrees) using horizontal projection variance.
    try:
        import numpy as np

        arr = np.asarray(img.resize((min(400, img.width), min(400, img.height))), dtype=np.float32)
        if arr.size > 0 and arr.std() > 5.0:
            best_angle = 0.0
            best_var = float(np.var(np.mean(255.0 - arr, axis=1)))
            for angle in (-6.0, -4.0, -2.0, 2.0, 4.0, 6.0):
                rotated = img.resize((min(400, img.width), min(400, img.height))).rotate(
                    angle, fillcolor=255
                )
                r_arr = np.asarray(rotated, dtype=np.float32)
                var = float(np.var(np.mean(255.0 - r_arr, axis=1)))
                if var > best_var * 1.08:
                    best_var = var
                    best_angle = angle
            if best_angle != 0.0:
                img = img.rotate(best_angle, expand=True, fillcolor=255)
    except Exception:
        pass

    return ImageOps.expand(img, border=24, fill=255)


def _auto_orient_with_osd(image, pytesseract):  # noqa: ANN001
    """Rotate sideways or upside-down scans upright when Tesseract OSD reports one."""
    try:
        osd = pytesseract.image_to_osd(
            image, output_type=pytesseract.Output.DICT, timeout=5
        )
        rotate = int(osd.get("rotate", 0) or 0)
        conf = float(osd.get("orientation_conf", 0.0) or 0.0)
        if rotate in (90, 180, 270) and conf >= 1.5:
            return image.rotate(-rotate, expand=True, fillcolor=255), True
    except Exception:
        pass
    return image, False


def text_from_pdf(
    data: bytes,
    *,
    max_ocr_pages: int = 10,
    ocr_budget_seconds: float | None = None,
    fast_ocr: bool = False,
) -> str:
    """Extract PDF text, using hybrid OCR for blank, scanned, or damaged pages."""
    if not data:
        raise InvalidDocumentError(
            "The uploaded PDF is empty. Upload a readable PDF or paste the notice text."
        )
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if getattr(reader, "is_encrypted", False):
            raise InvalidDocumentError(
                "Encrypted PDFs are not supported. Upload an unencrypted PDF or paste the notice text."
            )
        parts = [(page.extract_text() or "") for page in reader.pages[:30]]
    except InvalidDocumentError:
        raise
    except (PyPdfError, OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise InvalidDocumentError(
            "The uploaded PDF could not be read. Upload a valid, unencrypted PDF or paste the notice text."
        ) from exc
    embedded = "\n".join(parts).strip()[:30_000]
    if not embedded or _pdf_text_needs_ocr(embedded):
        if max_ocr_pages == 10 and ocr_budget_seconds is None and not fast_ocr:
            scanned = _ocr_pdf(data)
        else:
            page_map = _ocr_pdf_page_map(
                data,
                max_pages=max_ocr_pages,
                ocr_budget_seconds=ocr_budget_seconds,
                fast_pass=fast_ocr,
            )
            scanned = "\n".join(page_map[idx] for idx in sorted(page_map)).strip()
        if _usable_ocr(scanned, embedded):
            return scanned[:30_000]
        if not embedded and not scanned and _tesseract_available() is None:
            raise OcrUnavailable(
                "This PDF appears to be scanned and no Tesseract OCR engine is available. "
                "Please paste the notice text instead."
            )
    else:
        # Handle hybrid multi-page PDFs where e.g. page 1 has cover text but later
        # pages in the notice are scanned images.
        sparse_indices = [
            idx for idx, page_text in enumerate(parts[:max_ocr_pages]) if _page_needs_ocr(page_text)
        ]
        if sparse_indices:
            ocr_pages = _ocr_pdf_page_map(
                data,
                sparse_indices,
                max_pages=max_ocr_pages,
                ocr_budget_seconds=ocr_budget_seconds,
                fast_pass=fast_ocr,
            )
            if ocr_pages:
                merged = list(parts)
                replaced = False
                for idx, ocr_text in ocr_pages.items():
                    if idx < len(merged) and _usable_ocr(ocr_text, merged[idx]):
                        merged[idx] = ocr_text
                        replaced = True
                if replaced:
                    combined = "\n".join(p.strip() for p in merged if p.strip()).strip()[:30_000]
                    if combined:
                        return combined
    if not embedded:
        raise InvalidDocumentError(
            "No readable text was found in this PDF. Upload a text-readable copy or paste the notice text."
        )
    return embedded


def _page_needs_ocr(text: str) -> bool:
    cleaned = (text or "").strip()
    if len(cleaned) < 60:
        return True
    words = re.findall(r"[^\W\d_]{2,}", cleaned, re.UNICODE)
    return len(words) < 6


def _pdf_text_needs_ocr(text: str) -> bool:
    """Identify scan-like, CID-garbled, or badly encoded PDF text."""
    if len(text) < 120:
        return True
    if "(cid:" in text.lower() or text.count("\ufffd") >= 3:
        return True
    words = re.findall(r"[^\W\d_]{2,}", text, re.UNICODE)
    return len(words) < max(8, len(text) // 100)


def _usable_ocr(scanned: str, embedded: str) -> bool:
    words = re.findall(r"[^\W\d_]{2,}", scanned or "", re.UNICODE)
    embedded_words = re.findall(r"[^\W\d_]{2,}", embedded or "", re.UNICODE)
    return len(scanned or "") >= 40 and len(words) >= max(4, len(embedded_words) + 2)


def _ocr_pdf_page_map(
    data: bytes,
    page_indices: list[int] | None = None,
    *,
    max_pages: int = 10,
    ocr_budget_seconds: float | None = None,
    fast_pass: bool = False,
) -> dict[int, str]:
    """OCR selected PDF pages cleanly and return page_idx -> text within budget."""
    cmd = _tesseract_available()
    if cmd is None:
        return {}
    try:
        import pymupdf as fitz
        import pytesseract
        from PIL import Image
    except ImportError:
        return {}

    pytesseract.pytesseract.tesseract_cmd = cmd
    output: dict[int, str] = {}
    total_chars = 0
    deadline = (
        time.monotonic() + ocr_budget_seconds
        if ocr_budget_seconds is not None and ocr_budget_seconds > 0
        else None
    )
    try:
        document = fitz.open(stream=data, filetype="pdf")
        try:
            bounded_pages = max(1, max_pages)
            indices = (
                [idx for idx in page_indices if 0 <= idx < len(document)][:bounded_pages]
                if page_indices is not None
                else list(range(min(len(document), bounded_pages)))
            )
            for pos, idx in enumerate(indices):
                if pos > 0 and deadline is not None and time.monotonic() >= deadline:
                    break
                page = document[idx]
                if fast_pass:
                    scale = min(220.0 / 72.0, max(1.8, 1800.0 / max(1.0, float(page.rect.width))))
                else:
                    scale = min(300.0 / 72.0, max(2.2, 2400.0 / max(1.0, float(page.rect.width))))
                pixmap = page.get_pixmap(
                    matrix=fitz.Matrix(scale, scale),
                    colorspace=fitz.csGRAY,
                    alpha=False,
                )
                image = (
                    Image.frombytes("L", [pixmap.width, pixmap.height], pixmap.samples)
                    if hasattr(pixmap, "samples")
                    else Image.open(io.BytesIO(pixmap.tobytes("png")))
                )
                per_page_timeout = 15
                if deadline is not None:
                    rem = int(max(3.0, deadline - time.monotonic()))
                    per_page_timeout = min(15, rem)
                try:
                    page_text = _tesseract_image_to_string(
                        image,
                        pytesseract,
                        timeout=per_page_timeout,
                        fast_pass=fast_pass,
                    )
                except RuntimeError:
                    break
                if page_text:
                    output[idx] = page_text
                    total_chars += len(page_text)
                    if total_chars >= 30_000:
                        break
        finally:
            document.close()
    except Exception:  # damaged/unsupported PDFs fall back to embedded text
        return {}
    return output


def _ocr_pdf(data: bytes) -> str:
    """OCR a bounded number of pages and preserve partial text on timeout."""
    page_map = _ocr_pdf_page_map(data)
    if not page_map:
        return ""
    return "\n".join(page_map[idx] for idx in sorted(page_map)).strip()


def _run_ocr_data_pass(image, pytesseract, *, lang: str, psm: int, timeout: int | None) -> tuple[str, float, int]:  # noqa: ANN001
    config = f"--oem 3 --psm {psm} -c preserve_interword_spaces=1"
    data = pytesseract.image_to_data(
        image,
        lang=lang,
        config=config,
        timeout=timeout,
        output_type=pytesseract.Output.DICT,
    )
    texts = data.get("text", [])
    confs = data.get("conf", [])
    blocks = data.get("block_num", [])
    pars = data.get("par_num", [])
    lines_idx = data.get("line_num", [])

    line_tokens: dict[tuple[int, int, int], list[str]] = {}
    valid_confs: list[int] = []
    alpha_words = 0
    for i, raw_tok in enumerate(texts):
        tok = (raw_tok or "").strip()
        if not tok:
            continue
        b = int(blocks[i]) if i < len(blocks) else 0
        p = int(pars[i]) if i < len(pars) else 0
        ln = int(lines_idx[i]) if i < len(lines_idx) else 0
        line_tokens.setdefault((b, p, ln), []).append(tok)
        raw_conf = confs[i] if i < len(confs) else -1
        try:
            conf_val = int(float(raw_conf))
        except (TypeError, ValueError):
            conf_val = -1
        if conf_val >= 0:
            valid_confs.append(conf_val)
        if re.search(r"[^\W\d_]{2,}", tok, re.UNICODE):
            alpha_words += 1

    ordered_keys = sorted(line_tokens)
    rendered_lines: list[str] = []
    prev_par: tuple[int, int] | None = None
    for b, p, ln in ordered_keys:
        if prev_par is not None and (b, p) != prev_par:
            rendered_lines.append("")
        rendered_lines.append(" ".join(line_tokens[(b, p, ln)]))
        prev_par = (b, p)
    text = "\n".join(rendered_lines).strip()
    mean_conf = (sum(valid_confs) / len(valid_confs)) if valid_confs else 0.0
    return text, mean_conf, alpha_words


def _tesseract_image_to_string(
    image,
    pytesseract,
    *,
    timeout: int | None = None,
    fast_pass: bool = False,
) -> str:  # noqa: ANN001
    """Preprocess image, auto-correct sideways/upside-down scans via confidence+OSD, and OCR cleanly."""
    prepared = _preprocess_image_for_ocr(image)
    lang = _resolve_tesseract_langs(getattr(pytesseract.pytesseract, "tesseract_cmd", None))

    def _ocr_with_lang(img, psm: int = 3) -> tuple[str, float, int]:  # noqa: ANN001
        try:
            return _run_ocr_data_pass(img, pytesseract, lang=lang, psm=psm, timeout=timeout)
        except RuntimeError:
            raise
        except pytesseract.TesseractError:
            if lang == "eng":
                raise
            try:
                return _run_ocr_data_pass(img, pytesseract, lang="eng", psm=psm, timeout=timeout)
            except pytesseract.TesseractError:
                return "", 0.0, 0

    best_text, best_conf, best_words = _ocr_with_lang(prepared, psm=3)
    best_score = best_words * max(1.0, best_conf)

    if (not fast_pass and (best_conf < 72.0 or best_words < 10)) or (fast_pass and best_words < 5):
        rotated, did_rotate = _auto_orient_with_osd(prepared, pytesseract)
        if did_rotate:
            r_text, r_conf, r_words = _ocr_with_lang(rotated, psm=3)
            r_score = r_words * max(1.0, r_conf)
            if r_score > best_score:
                prepared = rotated
                best_text, best_conf, best_words, best_score = r_text, r_conf, r_words, r_score

    if (not fast_pass and (best_conf < 68.0 or best_words < 8)) or (fast_pass and best_words < 4):
        p6_text, p6_conf, p6_words = _ocr_with_lang(prepared, psm=6)
        p6_score = p6_words * max(1.0, p6_conf)
        if p6_score > best_score:
            best_text = p6_text

    return best_text


def text_from_image(data: bytes, *, timeout: int | None = None) -> str:
    """OCR image bytes via pytesseract, or raise OcrUnavailable if no engine."""
    cmd = _tesseract_available()
    if cmd is None:
        raise OcrUnavailable(
            "No Tesseract OCR engine is available. Please paste the notice text instead."
        )
    import pytesseract
    from PIL import Image, UnidentifiedImageError

    pytesseract.pytesseract.tesseract_cmd = cmd
    if Image.MAX_IMAGE_PIXELS is None or Image.MAX_IMAGE_PIXELS > 40_000_000:
        Image.MAX_IMAGE_PIXELS = 40_000_000
    try:
        image = Image.open(io.BytesIO(data))
        result = _tesseract_image_to_string(image, pytesseract, timeout=timeout)
    except OcrUnavailable:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, RuntimeError) as exc:
        raise InvalidDocumentError(
            "The uploaded image could not be read. Upload a valid PNG, JPEG, GIF, or WebP image."
        ) from exc
    if not re.search(r"[^\W\d_]{2,}", result, re.UNICODE):
        raise InvalidDocumentError(
            "No readable text could be extracted from this image. Upload a clearer image or paste the notice text."
        )
    return result


def acquire_text(
    *,
    text: str | None = None,
    pdf_bytes: bytes | None = None,
    image_bytes: bytes | None = None,
) -> str:
    """Return raw text from exactly one of pasted text, PDF bytes or image bytes.

    Raises OcrUnavailable for image input when no OCR engine exists.
    """
    if text is not None:
        return text.strip()
    if pdf_bytes is not None:
        return text_from_pdf(pdf_bytes)
    if image_bytes is not None:
        return text_from_image(image_bytes, timeout=25)
    raise ValueError("acquire_text requires one of: text, pdf_bytes, image_bytes")


# --- Field extraction ---------------------------------------------------------

_MONTHS = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|"
    r"Dec(?:ember)?)"
)
# e.g. "15 Sept", "22 September 2024", "September 15, 2024", "2024-09-15", "15/09/2024"
_DATE_RE_SRC = (
    rf"\b(?:\d{{1,2}}\s+{_MONTHS}(?:\s+\d{{4}})?"
    rf"|{_MONTHS}\s+\d{{1,2}}(?:,?\s+\d{{4}})?"
    r"|\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}[./-]\d{1,2}[./-]\d{2,4})\b"
)
_DATE_RE = re.compile(_DATE_RE_SRC, re.IGNORECASE)

_ISSUER_RE = re.compile(
    r"(?:^|\n)\s*(?:Issued\s+by|Office\s+of|Department\s+of|(?:From|Issuer)\s*[:\-])\s*[:\-]?\s*(.+)",
    re.IGNORECASE,
)
# Deadline cue words. Anchored so the generic "by <date>" cue only fires when a
# date actually follows, and never on the word "by" inside "Issued by:" (the
# issuer line) which previously drove the harness deadline F1 to ~0.0.
# Explicit cues (deadline / due / last date / closes on / cutoff / register by /
# submit by / extended to) capture the trailing clause; a plain "by" or
# "extended to" must be immediately followed by a date to count.
_DEADLINE_EXPLICIT_RE = re.compile(
    r"\b(?:deadline|due\s+date|due|last\s+date(?:\s+of\s+\w+)?|closes?(?:\s+on)?|cutoff)"
    r"\s*(?:is|:|-)?\s*(.+?)(?:(?<!\d)\.(?!\d)|\n|$)",
    re.IGNORECASE,
)
# "by <date>" / "extended to <date>" / "before <date>" — but NOT "Issued by".
_DEADLINE_BY_RE = re.compile(
    rf"(?<!issued )(?<!\w)\b(?:extended\s+(?:to|up\s*to)|register\s+by|submit\s+by|before|by)\s+"
    rf"({_DATE_RE_SRC})",
    re.IGNORECASE,
)
_AUDIENCE_RE = re.compile(
    r"(?:to all|attention|for(?:\s+all)?|audience)\s*[:\-]?\s*"
    r"([A-Za-z][A-Za-z\s,]{2,60}?students?[A-Za-z\s,]{0,40})",
    re.IGNORECASE,
)
_REFERENCE_NO_RE = re.compile(
    r"(?:^|\n|\b)(?:ref(?:erence)?\s*(?:no\.?|number|#)?|circular\s*(?:no\.?|code)?|"
    r"notification\s*(?:no\.?|#)|memo\s*(?:no\.?|#)|letter\s*(?:no\.?|#))\s*[:\-]?\s*"
    r"([A-Za-z0-9][A-Za-z0-9/.\-_]{2,48})",
    re.IGNORECASE,
)


def _extract_reference_no(text: str) -> tuple[str | None, float]:
    """Extract an explicit reference or circular identifier when present."""
    for match in _REFERENCE_NO_RE.finditer(text):
        token = match.group(1).strip(" \t.,;:-")
        if any(ch.isdigit() for ch in token) and len(token) >= 3:
            return (token[:80], 0.85)
    return (None, 0.0)
_ACTION_VERBS = (
    "postponed",
    "rescheduled",
    "cancelled",
    "canceled",
    "extended",
    "corrected",
    "advanced",
    "moved",
    "will be held",
    "is scheduled",
    "must",
    "required to",
)


def _extract_deadline(text: str) -> tuple[str | None, float]:
    """Extract the deadline as a date near a deadline cue.

    Strategy (in priority order):
    1. A "<cue> <date>" phrase (``register by``/``submit by``/``extended to``/
       ``before``/bare ``by``) that is immediately followed by a date. The bare
       ``by`` cue explicitly excludes the ``Issued by:`` issuer line, which was
       the source of the harness deadline-F1 regression. Returns just the date.
    2. An explicit deadline cue word (``deadline``/``due``/``last date``/
       ``closes``/``cutoff``); the first date inside the captured clause is
       preferred, otherwise the trimmed clause itself.

    Returns ``(value, confidence)`` or ``(None, 0.0)`` when no deadline is found.
    """
    by_match = _DEADLINE_BY_RE.search(text)
    if by_match:
        return (by_match.group(1).strip(), 0.85)

    explicit = _DEADLINE_EXPLICIT_RE.search(text)
    if explicit:
        clause = explicit.group(1).strip()
        date_in_clause = _DATE_RE.search(clause)
        if date_in_clause:
            return (date_in_clause.group(0).strip(), 0.8)
        # No date in the clause: keep a short trimmed value only, avoiding
        # runaway multi-clause captures.
        short = clause.split(",")[0].strip()
        return (short or None, 0.5) if short else (None, 0.0)

    return (None, 0.0)


def extract_fields(text: str) -> dict[str, tuple[str | None, float]]:
    """Rule/regex based extractor for issuer, date, deadline, audience, action.

    Returns a mapping ``field_name -> (value, confidence)``; missing fields get
    ``(None, 0.0)``.
    """
    fields: dict[str, tuple[str | None, float]] = {}

    # issuer: require an explicit marker. A notice body or subject line must
    # never be presented as the institution that issued it.
    issuer_match = _ISSUER_RE.search(text)
    if issuer_match:
        fields["issuer"] = (issuer_match.group(1).strip(), 0.8)
    else:
        fields["issuer"] = (None, 0.0)

    # date: prefer printed notice dates over scraper-added Publication date headers.
    non_pub_lines = [
        line
        for line in text.splitlines()
        if not re.match(r"^\s*(?:publication\s+date|published(?:\s+date|\s+on)?)\s*:", line, re.IGNORECASE)
    ]
    date_match = _DATE_RE.search("\n".join(non_pub_lines)) or _DATE_RE.search(text)
    fields["date"] = (
        (date_match.group(0).strip(), 0.85) if date_match else (None, 0.0)
    )

    # deadline: prefer a "<cue> <date>" match (register/submit by, extended to,
    # before, or a bare "by" that is NOT the "Issued by:" issuer line) which
    # yields just the date; otherwise fall back to an explicit deadline phrase
    # and pull the first date out of its clause.
    fields["deadline"] = _extract_deadline(text)

    # audience: e.g. "all first-year students".
    audience_match = _AUDIENCE_RE.search(text)
    fields["audience"] = (
        (audience_match.group(1).strip(), 0.6) if audience_match else (None, 0.0)
    )

    # reference_no: circular / notification / memo reference code when cited.
    fields["reference_no"] = _extract_reference_no(text)

    # action: the sentence/clause containing a known action verb.
    action_value: str | None = None
    sentence_break = re.compile(r"(?<!\d)\.(?!\d)|\n")
    for verb in _ACTION_VERBS:
        match = re.search(rf"\b{re.escape(verb)}\b", text, re.IGNORECASE)
        if match is not None:
            idx = match.start()
            before = text[:idx]
            prev_breaks = list(sentence_break.finditer(before))
            start = prev_breaks[-1].end() if prev_breaks else 0
            after_match = sentence_break.search(text, match.end())
            end = after_match.start() if after_match else len(text)
            action_value = text[start:end].strip()
            break
    fields["action"] = (
        (action_value, 0.7) if action_value else (None, 0.0)
    )

    return fields


def extract(
    *,
    text: str | None = None,
    pdf_bytes: bytes | None = None,
    image_bytes: bytes | None = None,
) -> ExtractionResult:
    """Run the full pipeline and return only redacted text + extracted fields.

    Fields are extracted from the redacted text so no personal data leaks into
    stored field values either.
    """
    raw = normalize_unicode_text(
        acquire_text(text=text, pdf_bytes=pdf_bytes, image_bytes=image_bytes)
    )
    redacted_text = redact(raw)
    fields = extract_fields(redacted_text)
    return ExtractionResult(redacted_text=redacted_text, fields=fields)
