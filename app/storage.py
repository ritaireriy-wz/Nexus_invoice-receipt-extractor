"""Where originals and page images are kept: a folder on disk, or the database.

A folder suits one computer. The database suits hosts such as Vercel, where nothing written to
disk lasts. Names on disk come from ids, never from the upload.
"""

import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Document, StoredFile


def _in_database() -> bool:
    return get_settings().file_store == "database"


def _folder(document: Document) -> Path:
    return get_settings().data_dir / "files" / document.business_id / document.id


def _original_name(document: Document) -> str:
    return f"original.{document.extension}"


def save(session: Session, document: Document, data: bytes, pages: list) -> None:
    """Keeps the original and its pages. In the database they commit along with the document."""
    files = {_original_name(document): data}
    for number, page in enumerate(pages, 1):
        image = BytesIO()
        page.save(image, "JPEG", quality=85)
        files[f"page-{number}.jpg"] = image.getvalue()
    if _in_database():
        for name, content in files.items():
            session.add(StoredFile(document_id=document.id, name=name, content=content))
        return
    _folder(document).mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (_folder(document) / name).write_bytes(content)


def _read(session: Session, document: Document, name: str) -> bytes:
    if not _in_database():
        return (_folder(document) / name).read_bytes()
    content = session.scalar(
        select(StoredFile.content).where(
            StoredFile.document_id == document.id, StoredFile.name == name
        )
    )
    if content is None:
        raise FileNotFoundError(f"{name} is missing for document {document.id}")
    return content


def original(session: Session, document: Document) -> bytes:
    return _read(session, document, _original_name(document))


def page_image(session: Session, document: Document, number: int) -> bytes:
    return _read(session, document, f"page-{number}.jpg")


@contextmanager
def original_path(session: Session, document: Document) -> Iterator[Path]:
    """The original as a file, for tools that need a path."""
    if not _in_database():
        yield _folder(document) / _original_name(document)
        return
    with tempfile.TemporaryDirectory(prefix="extractor-") as folder:
        path = Path(folder) / _original_name(document)
        path.write_bytes(original(session, document))
        yield path


def remove(document: Document) -> None:
    """Clears the folder. Files in the database go with their document."""
    if not _in_database():
        shutil.rmtree(_folder(document), ignore_errors=True)
