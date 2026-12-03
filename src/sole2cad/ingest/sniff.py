"""File-type detection by magic bytes, hashing, and the confidentiality check."""

from __future__ import annotations

import fnmatch
import hashlib
from pathlib import Path
from typing import Literal

Kind = Literal["pdf", "tiff", "png", "jpg", "heic", "unknown"]


def sniff(path: str | Path) -> Kind:
    with open(path, "rb") as fh:
        head = fh.read(32)
    if head.startswith(b"%PDF"):
        return "pdf"
    if head[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):  # TIFF / BigTIFF
        return "tiff"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head[4:8] == b"ftyp" and head[8:12] in (
        b"heic",
        b"heix",
        b"hevc",
        b"heim",
        b"heis",
        b"mif1",
        b"msf1",
    ):
        return "heic"
    # Some PDFs have junk before the header (allowed within the first 1024 bytes).
    with open(path, "rb") as fh:
        if b"%PDF-" in fh.read(1024):
            return "pdf"
    return "unknown"


def sha256(path: str | Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(chunk):
            h.update(block)
    return h.hexdigest()


def is_confidential(path: str | Path, patterns: list[str], metadata: dict | None = None) -> bool:
    """True if the file name, or any metadata string, matches a confidential pattern.

    Matching is case-insensitive. Metadata values are checked both whole and word by word,
    so a PDF titled "Outsole tech pack - Confidential" matches the pattern "*confidential*".
    """
    name = Path(path).name
    pats = [p.lower() for p in patterns]
    if any(fnmatch.fnmatch(name.lower(), p) for p in pats):
        return True
    for value in (metadata or {}).values():
        if not isinstance(value, str) or not value:
            continue
        tokens = [value.lower(), *value.lower().replace("_", " ").split()]
        if any(fnmatch.fnmatch(t, p) for t in tokens for p in pats):
            return True
    return False
