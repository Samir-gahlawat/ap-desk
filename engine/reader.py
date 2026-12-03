"""Stage 2: turn a PDF into lines of text.

Per page: if the page has a text layer, read it directly (fast, exact).
If not, render the page to an image, clean it, and run OCR (Tesseract).
Every line keeps a confidence number: 1.0 for text layer, the OCR word confidence for scans.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

import numpy as np

from . import config
from .util import clean_text


class Unreadable(Exception):
    """The file cannot be opened as a PDF, or it holds nothing readable."""


@dataclass
class Line:
    text: str
    page: int
    conf: float          # 0..1
    method: str          # "text" or "ocr"


@dataclass
class DocRead:
    lines: list[Line]
    pages: list[dict]
    method: str          # "text", "ocr", or "mixed"
    avg_conf: float

    @property
    def text(self) -> str:
        return "\n".join(l.text for l in self.lines)


LogFn = Callable[..., None]


def _noop(*a, **k):  # pragma: no cover
    pass


def read_pdf(path: str, log: LogFn = _noop) -> DocRead:
    import pdfplumber

    try:
        pdf = pdfplumber.open(path)
    except Exception as e:  # corrupt, encrypted, not a PDF
        raise Unreadable(f"The file cannot be opened as a PDF ({type(e).__name__}: {str(e)[:120]})") from e

    lines: list[Line] = []
    pages: list[dict] = []
    with pdf:
        n = len(pdf.pages)
        if n == 0:
            raise Unreadable("The PDF has no pages")
        if n > config.MAX_PAGES:
            log(f"PDF has {n} pages. Only the first {config.MAX_PAGES} are read.", level="warn")
        for i, page in enumerate(pdf.pages[: config.MAX_PAGES], start=1):
            try:
                nchars = len(page.chars)
            except Exception as e:
                raise Unreadable(f"Page {i} cannot be read ({type(e).__name__})") from e
            if nchars >= config.MIN_TEXT_CHARS_PER_PAGE:
                try:
                    txt = page.extract_text(x_tolerance=1.5, y_tolerance=3) or ""
                except Exception as e:
                    raise Unreadable(f"Text on page {i} cannot be read ({type(e).__name__})") from e
                page_lines = [clean_text(t) for t in txt.splitlines()]
                page_lines = [t for t in page_lines if t]
                for t in page_lines:
                    lines.append(Line(t, i, 1.0, "text"))
                pages.append(dict(page=i, method="text", chars=nchars, lines=len(page_lines), confidence=1.0))
                log(f"Page {i}: text layer found ({nchars} characters). Read directly, no OCR.", page=i)
            else:
                log(f"Page {i}: no text layer ({nchars} characters). It is an image. Starting OCR.", page=i, level="warn")
                ocr_lines, info = _ocr_page(path, i, log)
                lines.extend(ocr_lines)
                pages.append(dict(page=i, method="ocr", chars=nchars, lines=len(ocr_lines), **info))

    if not lines:
        raise Unreadable("No text could be read from the document (blank page or unreadable scan)")
    methods = {p["method"] for p in pages}
    method = "mixed" if len(methods) > 1 else methods.pop()
    avg = sum(l.conf for l in lines) / len(lines)
    return DocRead(lines=lines, pages=pages, method=method, avg_conf=round(avg, 3))


# ----------------------------------------------------------------------------
# OCR
# ----------------------------------------------------------------------------
def _estimate_skew(gray: np.ndarray) -> float:
    """Projection-profile skew estimate in degrees (positive = text rotated counter-clockwise)."""
    from PIL import Image

    img = Image.fromarray(gray)
    scale = 900 / max(img.size)
    small = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))))
    arr = np.asarray(small)
    thr = arr < min(180, float(arr.mean()) - 25)
    if thr.sum() < 200:
        return 0.0
    best_angle, best_score = 0.0, -1.0
    mask_img = Image.fromarray((thr * 255).astype("uint8"))
    for a in np.arange(-3.0, 3.01, 0.25):
        rot = np.asarray(mask_img.rotate(float(a), resample=Image.NEAREST, fillcolor=0)) > 0
        prof = rot.sum(axis=1).astype("float64")
        score = float(np.var(prof))
        if score > best_score:
            best_score, best_angle = score, float(a)
    return best_angle


def _prepare(img):
    """Grey, deskew, boost contrast. Returns (PIL image, info dict)."""
    from PIL import Image, ImageOps

    gray = ImageOps.grayscale(img)
    angle = _estimate_skew(np.asarray(gray))
    if abs(angle) >= 0.3:
        gray = gray.rotate(angle, resample=Image.BICUBIC, expand=False, fillcolor=255)
    gray = ImageOps.autocontrast(gray, cutoff=1)
    return gray, dict(deskew_degrees=round(angle, 2))


_OCR_LINE_FIXES = [
    (re.compile(r"\bS(?=\d{1,3}(?:,\d{3})*\.\d{2}\b)"), "$"),        # "S1,150.00" -> "$1,150.00"
    (re.compile(r"(?<=\d)[oO](?=\d)"), "0"),                            # "1o5" -> "105"
]


def _fix_ocr(t: str) -> str:
    for rx, rep in _OCR_LINE_FIXES:
        t = rx.sub(rep, t)
    return t


def _ocr_page(path: str, pageno: int, log: LogFn) -> tuple[list[Line], dict]:
    try:
        import pytesseract
        from pdf2image import convert_from_path
        from pytesseract import Output
    except Exception as e:  # pragma: no cover
        raise Unreadable(f"OCR is not available on this server ({type(e).__name__})") from e

    try:
        img = convert_from_path(path, dpi=config.OCR_DPI, first_page=pageno, last_page=pageno)[0]
    except Exception as e:
        raise Unreadable(f"Page {pageno} cannot be rendered for OCR ({type(e).__name__})") from e
    log(f"Page {pageno}: rendered at {config.OCR_DPI} dpi ({img.width}x{img.height} pixels).", page=pageno)

    prepared, info = _prepare(img)
    log(f"Page {pageno}: image cleaned (grey, deskew {info['deskew_degrees']} degrees, contrast).", page=pageno)

    try:
        data = pytesseract.image_to_data(prepared, config="--oem 3 --psm 6", output_type=Output.DICT)
    except Exception as e:
        raise Unreadable(f"OCR failed on page {pageno} ({type(e).__name__}: {str(e)[:100]})") from e

    groups: dict[tuple, dict] = {}
    for i, word in enumerate(data["text"]):
        word = (word or "").strip()
        if not word:
            continue
        conf = float(data["conf"][i])
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        g = groups.setdefault(key, dict(words=[], confs=[], top=[]))
        g["words"].append(word)
        if conf >= 0:
            g["confs"].append(conf)
        g["top"].append(data["top"][i])

    out: list[Line] = []
    for key, g in sorted(groups.items(), key=lambda kv: (float(np.mean(kv[1]["top"])), kv[0])):
        text = clean_text(_fix_ocr(" ".join(g["words"])))
        if len(re.sub(r"[^A-Za-z0-9]", "", text)) < 2:
            continue  # speckle noise
        conf = (sum(g["confs"]) / len(g["confs"]) / 100.0) if g["confs"] else 0.0
        out.append(Line(text, pageno, round(conf, 3), "ocr"))
    if not out:
        return [], dict(confidence=0.0, **info)
    avg = sum(l.conf for l in out) / len(out)
    low = sum(1 for l in out if l.conf < 0.75)
    log(f"Page {pageno}: OCR read {len(out)} lines. Average confidence {avg:.0%}. Lines under 75%: {low}.",
        page=pageno, data=dict(avg_confidence=round(avg, 3), low_lines=low))
    return out, dict(confidence=round(avg, 3), **info)
