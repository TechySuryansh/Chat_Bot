"""Content validation and bounded extraction for workspace uploads."""
import csv
import io
import json
import re
import warnings
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from backend import rag_utils, workspace_store as store
from backend.security import MAX_UPLOAD, WorkspaceError, upload_limit

IMAGE_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
TEXT_SUFFIXES = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".py", ".js", ".ts", ".tsx", ".jsx",
    ".css", ".html", ".sql", ".java", ".go", ".rs", ".c", ".cpp", ".rb", ".sh",
    ".xml", ".yaml", ".yml", ".log", ".rst",
}
MAX_TEXT = 180_000


def clean_image(data):
    from PIL import Image, ImageOps

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=list(IMAGE_TYPES)) as image:
                if image.width * image.height > 20_000_000:
                    raise ValueError("Image limit")
                image = ImageOps.exif_transpose(image)
                image.thumbnail((2048, 2048))
                stream = io.BytesIO()
                image.convert("RGB").save(stream, "JPEG", quality=88)
                return stream.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise WorkspaceError("Choose a valid PNG, JPEG, or WebP image.", 415) from None


def ooxml(data, extension):
    from defusedxml.ElementTree import fromstring
    from defusedxml.common import DefusedXmlException

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 400 or sum(entry.file_size for entry in entries) > 20 * 1024 * 1024:
                raise WorkspaceError("This document expands beyond the processing limit.", 413)
            if any(entry.flag_bits & 1 for entry in entries):
                raise WorkspaceError("Encrypted Office files are unsupported.", 415)
            if extension == ".docx":
                root = fromstring(archive.read("word/document.xml"))
                return "\n".join("".join(node.itertext()) for node in root.iter() if node.tag.endswith("}p"))
            names = set(archive.namelist())
            if "xl/workbook.xml" not in names:
                raise KeyError("workbook")
            shared = []
            if "xl/sharedStrings.xml" in names:
                root = fromstring(archive.read("xl/sharedStrings.xml"))
                shared = ["".join(node.itertext()) for node in root if node.tag.endswith("}si")]
            sheets = sorted(name for name in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name))[:15]
            lines = []
            for name in sheets:
                lines.append(Path(name).stem)
                root = fromstring(archive.read(name))
                for row in root.iter():
                    if not row.tag.endswith("}row"):
                        continue
                    cells = []
                    for cell in row:
                        if not cell.tag.endswith("}c"):
                            continue
                        value = next((node.text or "" for node in cell if node.tag.endswith("}v")), "")
                        if cell.get("t") == "s" and value.isdecimal() and int(value) < len(shared):
                            value = shared[int(value)]
                        if cell.get("t") == "inlineStr":
                            value = "".join(node.text or "" for node in cell.iter() if node.tag.endswith("}t"))
                        cells.append(f"{cell.get('r', '')}={value}")
                    lines.append(" | ".join(cells))
                    if len(lines) >= 2500:
                        return "\n".join(lines)
            return "\n".join(lines)
    except (KeyError, OSError, RuntimeError, zipfile.BadZipFile, ElementTree.ParseError, DefusedXmlException):
        raise WorkspaceError("Could not read this Office document.", 422) from None


def ingest(owner, data, filename, project=None):
    if not data or len(data) > MAX_UPLOAD:
        raise WorkspaceError("Choose a nonempty file of 8 MB or less.", 413)
    name = rag_utils.document_name(filename)
    suffix = Path(name).suffix.lower()
    media, text, blob = "text/plain", "", None
    with upload_limit.claim(owner):
        if suffix in {".png", ".jpg", ".jpeg", ".webp"}:
            blob = clean_image(data)
            media = "image/jpeg"
        elif suffix == ".pdf" and data.startswith(b"%PDF-"):
            pages = rag_utils._extract_pages(data)
            text = "\n\n".join(f"[Page {number}]\n{page}" for number, page in enumerate(pages, 1) if page.strip())
            media = "application/pdf"
        elif suffix in {".docx", ".xlsx"} and data.startswith(b"PK\x03\x04"):
            text = ooxml(data, suffix)
            media = "application/vnd.openxmlformats-officedocument"
        elif suffix in TEXT_SUFFIXES:
            try:
                text = data[:MAX_TEXT * 2].decode("utf-8-sig")
                if "\x00" in text:
                    raise UnicodeError()
                if suffix == ".json":
                    text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
                if suffix in {".csv", ".tsv"}:
                    rows = csv.reader(io.StringIO(text), delimiter="\t" if suffix == ".tsv" else ",")
                    text = "\n".join(" | ".join(row) for row in rows)
            except (UnicodeError, ValueError, csv.Error, RecursionError):
                raise WorkspaceError("Choose a valid UTF-8 text, JSON, or delimited data file.", 422) from None
        else:
            raise WorkspaceError("Unsupported file type or invalid file signature.", 415)
        if not blob and not text.strip():
            raise WorkspaceError("This file contains no searchable text.", 422)
        return store.store_file(owner, project, name, media, text[:MAX_TEXT], blob or data, len(data))


def context(owner, project, attached, question):
    terms = set(re.findall(r"\w{3,}", question.casefold()))
    explicit = set(attached)
    file_ids = list(attached)
    if project:
        file_ids.extend(item["id"] for item in store.files(owner, project)[:20] if item["id"] not in explicit)
    images = []
    passages = []
    for key in file_ids:
        name, media, full_text, blob, scope = store.file_record(owner, key, include_blob=False)
        if scope is not None and scope != project:
            raise WorkspaceError("Select the attachment from its project.", 403)
        if media.startswith("image/") and key in explicit:
            _, _, _, blob, _ = store.file_record(owner, key)
            images.append((media, blob))
        if full_text:
            for start in range(0, len(full_text), 1350):
                excerpt = full_text[max(0, start - 100):start + 1350]
                match = len(terms.intersection(re.findall(r"\w{3,}", excerpt.casefold())))
                passages.append((match + (4 if key in explicit else 0), name, excerpt))
    passages.sort(key=lambda item: item[0], reverse=True)
    return "\n\n".join(f"File {name}\n{excerpt}" for _, name, excerpt in passages[:8]), images[:4]
