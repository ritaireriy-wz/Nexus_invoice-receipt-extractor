"""Where originals and page images are kept. Names come from ids, never from the upload."""

import shutil
from pathlib import Path

from app.config import get_settings
from app.models import Document


def folder(document: Document) -> Path:
    return get_settings().data_dir / "files" / document.business_id / document.id


def original(document: Document) -> Path:
    return folder(document) / f"original.{document.extension}"


def page_image(document: Document, number: int) -> Path:
    return folder(document) / f"page-{number}.jpg"


def save(document: Document, data: bytes, pages: list) -> None:
    folder(document).mkdir(parents=True, exist_ok=True)
    original(document).write_bytes(data)
    for number, page in enumerate(pages, 1):
        page.save(page_image(document, number), "JPEG", quality=85)


def remove(document: Document) -> None:
    shutil.rmtree(folder(document), ignore_errors=True)
