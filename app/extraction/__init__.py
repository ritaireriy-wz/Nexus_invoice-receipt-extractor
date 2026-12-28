"""Reading documents: page text first, then the fields. See read_document()."""

from app.extraction.base import ExtractedDocument, ExtractedLine, Reading
from app.extraction.reader import FileProblem, render_pages, sniff_type

__all__ = [
    "ExtractedDocument",
    "ExtractedLine",
    "FileProblem",
    "Reading",
    "get_extractor",
    "render_pages",
    "sniff_type",
]


def get_extractor(name: str | None = None):
    """The extractor chosen in the settings. Both have the same extract(path, reading) method."""
    from app.config import get_settings

    if (name or get_settings().extractor) == "claude":
        from app.extraction.claude import ClaudeExtractor

        return ClaudeExtractor()
    from app.extraction.local import LocalExtractor

    return LocalExtractor()
