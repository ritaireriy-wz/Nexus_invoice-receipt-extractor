"""Turns a PDF, scan or photo into rows of text, page images and any KRA QR link."""

import math
import statistics
import threading
from functools import lru_cache
from io import BytesIO
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageOps, UnidentifiedImageError

from app.extraction.base import Reading, Segment

Image.MAX_IMAGE_PIXELS = 60_000_000

# PDFium and the OCR models are not safe to use from two threads at once.
_pdf_lock = threading.Lock()
_ocr_lock = threading.Lock()

MIN_PDF_CHARACTERS = 30
OCR_LONG_EDGE = 2000


class FileProblem(Exception):
    """A file we cannot use. The message is written for the person who uploaded it."""


def sniff_type(data: bytes) -> str:
    """Decides the type from the content, because a file name can say anything."""
    if data[:1024].lstrip().startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    raise FileProblem("This file type is not supported. Upload a PDF, JPG or PNG.")


def render_pages(data: bytes, extension: str, max_pages: int) -> list[Image.Image]:
    """Opens the file and draws each page. Raises FileProblem when it can't be opened."""
    if extension == "pdf":
        with _pdf_lock:
            try:
                pdf = pdfium.PdfDocument(data)
            except pdfium.PdfiumError as error:
                if "password" in str(error).lower():
                    raise FileProblem(
                        "This PDF is locked with a password. Remove the password and try again."
                    ) from error
                raise FileProblem("This PDF is damaged and can't be opened.") from error
            try:
                if len(pdf) == 0:
                    raise FileProblem("This PDF has no pages.")
                if len(pdf) > max_pages:
                    raise FileProblem(
                        f"This PDF has {len(pdf)} pages. The limit is {max_pages}, "
                        "so split it into one file per document."
                    )
                images = []
                for page in pdf:
                    # Cap the size so a page with huge dimensions can't exhaust memory.
                    scale = min(2.2, 2600 / max(page.get_size()))
                    images.append(page.render(scale=scale).to_pil().convert("RGB"))
                return images
            except pdfium.PdfiumError as error:
                raise FileProblem("This PDF is damaged and can't be opened.") from error
            finally:
                pdf.close()
    try:
        with Image.open(BytesIO(data)) as image:
            upright = ImageOps.exif_transpose(image).convert("RGB")
    except Image.DecompressionBombError as error:
        raise FileProblem("This image is too large. Take the photo at a lower size.") from error
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as error:
        raise FileProblem("This image is damaged and can't be opened.") from error
    upright.thumbnail((2600, 2600))
    return [upright]


def read_file(path: Path, pages: list[Image.Image]) -> Reading:
    """Uses the PDF's own text where there is some, and OCR for scans and photos."""
    page_segments: list[list[Segment]] = []
    if path.suffix == ".pdf":
        page_segments = _pdf_segments(path)
    used_ocr = False
    rows: list[list[Segment]] = []
    for index, image in enumerate(pages):
        segments = page_segments[index] if index < len(page_segments) else []
        if sum(len(s.text) for s in segments) < MIN_PDF_CHARACTERS:
            segments = _ocr_segments(image)
            used_ocr = True
        rows.extend(group_rows(segments))
    return Reading(rows=rows, qr_url=_find_qr(pages), used_ocr=used_ocr)


def _pdf_segments(path: Path) -> list[list[Segment]]:
    result = []
    with _pdf_lock:
        pdf = pdfium.PdfDocument(path)
        try:
            for page in pdf:
                height = page.get_height()
                textpage = page.get_textpage()
                segments = []
                for index in range(textpage.count_rects()):
                    left, bottom, right, top = textpage.get_rect(index)
                    text = textpage.get_text_bounded(left, bottom, right, top).strip()
                    if text:
                        text = " ".join(text.split())
                        segments.append(Segment(text, left, height - top, right, height - bottom))
                result.append(segments)
        finally:
            pdf.close()
    return result


@lru_cache
def _ocr_engine():
    from rapidocr import RapidOCR

    return RapidOCR(params={"Global.log_level": "error"})


def _ocr_segments(image: Image.Image) -> list[Segment]:
    small = image.copy()
    small.thumbnail((OCR_LONG_EDGE, OCR_LONG_EDGE))
    with _ocr_lock:
        output = _ocr_engine()(np.asarray(small)[:, :, ::-1])
    if output.boxes is None:
        return []
    boxes = [np.asarray(box, dtype=float) for box in output.boxes]
    # Photos are rarely straight. Turn the boxes back by the typical slope of the text.
    slopes = [
        math.atan2(b[1][1] - b[0][1], b[1][0] - b[0][0])
        for b in boxes
        if b[1][0] - b[0][0] > 2 * abs(b[3][1] - b[0][1])
    ]
    angle = -statistics.median(slopes) if slopes else 0.0
    turn = np.array([[math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]])
    segments = []
    for box, text in zip(boxes, output.txts, strict=True):
        points = box @ turn.T
        (x0, y0), (x1, y1) = points.min(axis=0), points.max(axis=0)
        if text.strip():
            segments.append(Segment(text.strip(), x0, y0, x1, y1))
    return segments


def group_rows(segments: list[Segment]) -> list[list[Segment]]:
    """Puts pieces of text that share a line together, left to right, top to bottom."""
    rows: list[list[Segment]] = []
    for segment in sorted(segments, key=lambda s: s.middle):
        if rows:
            row = rows[-1]
            middle = statistics.fmean(s.middle for s in row)
            if abs(segment.middle - middle) < 0.5 * min(segment.height, row[-1].height):
                row.append(segment)
                continue
        rows.append([segment])
    return [_join_close(sorted(row, key=lambda s: s.x0)) for row in rows]


def _join_close(row: list[Segment]) -> list[Segment]:
    joined = [row[0]]
    for segment in row[1:]:
        last = joined[-1]
        if segment.x0 - last.x1 < 0.6 * min(last.height, segment.height):
            joined[-1] = Segment(
                f"{last.text} {segment.text}",
                last.x0,
                min(last.y0, segment.y0),
                max(last.x1, segment.x1),
                max(last.y1, segment.y1),
            )
        else:
            joined.append(segment)
    return joined


def _find_qr(pages: list[Image.Image]) -> str | None:
    import cv2

    detector = cv2.QRCodeDetector()
    for page in pages:
        gray = np.asarray(page.convert("L"))
        for scale in (1.0, 2.0):
            view = gray if scale == 1.0 else cv2.resize(gray, None, fx=scale, fy=scale)
            try:
                text, _points, _code = detector.detectAndDecode(view)
            except cv2.error:
                continue
            if text.lower().startswith(("http://", "https://")):
                return text[:1000]
    return None
