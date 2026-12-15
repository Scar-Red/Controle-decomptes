import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol
from uuid import uuid4

from PIL import Image


MAX_FILE_SIZE = 20 * 1024 * 1024
MAX_BATCH_SIZE = 100 * 1024 * 1024
MAX_IMAGE_PIXELS = 32_000_000
IMAGE_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG"}
DOCUMENT_ACCEPT = ".pdf"
DOCUMENT_FORMATS = "PDF"
TEXT_ACCEPT = ",".join((DOCUMENT_ACCEPT, *IMAGE_FORMATS))
TEXT_FORMATS = "PDF, JPG, JPEG ou PNG"
BOARD_ACCEPT = ".xlsx"


class Upload(Protocol):
    filename: str | None
    file: BinaryIO


class FileError(ValueError):
    pass


@dataclass(frozen=True)
class StoredFile:
    name: str
    path: str
    sha256: str
    size: int = 0


def validate_document(upload: Upload, *, workbook: bool = False, allow_images: bool = False) -> str:
    """Check the document format and return a safe filename for transmission or storage."""
    original = (upload.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem, extension = Path(original).stem, Path(original).suffix.lower()
    if workbook and extension != BOARD_ACCEPT:
        raise FileError("Sélectionnez un bordereau Excel au format .xlsx.")
    if not workbook and extension != DOCUMENT_ACCEPT and not (allow_images and extension in IMAGE_FORMATS):
        formats = TEXT_FORMATS if allow_images else DOCUMENT_FORMATS
        raise FileError(f"Sélectionnez un document au format {formats}.")

    upload.file.seek(0)
    try:
        if upload.file.seek(0, 2) > MAX_FILE_SIZE:
            raise FileError("Un document ne peut pas dépasser 20 Mio.")
        upload.file.seek(0)
        if workbook:
            if upload.file.read(4) != b"PK\x03\x04":
                raise FileError("Le contenu du fichier ne correspond pas à un classeur XLSX.")
        elif extension == DOCUMENT_ACCEPT:
            if b"%PDF-" not in upload.file.read(1024):
                raise FileError("Le contenu du fichier ne correspond pas à son format.")
        else:
            expected = IMAGE_FORMATS[extension]
            with Image.open(upload.file, formats=[expected]) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    raise FileError("L’image ne peut pas dépasser 32 mégapixels.")
                if getattr(image, "n_frames", 1) != 1:
                    raise FileError("Sélectionnez une image fixe.")
                image.load()
    except FileError:
        raise
    except Image.DecompressionBombError as error:
        raise FileError("L’image ne peut pas dépasser 32 mégapixels.") from error
    except (OSError, SyntaxError, ValueError) as error:
        raise FileError("L’image est illisible ou son contenu ne correspond pas à son format.") from error
    finally:
        upload.file.seek(0)

    stem = "".join(c if c.isprintable() and c != "%" else "_" for c in stem)
    return (stem or "document")[:179 - len(extension)] + extension


class FileStore:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()

    def open_path(self, relative: str) -> Path:
        path = (self.root / relative).resolve()
        if path == self.root or not path.is_relative_to(self.root):
            raise FileError("Le chemin du document est invalide.")
        return path

    def delete(self, relative: str) -> None:
        self.open_path(relative).unlink(missing_ok=True)

    def save(self, upload: Upload, directory: str = "decomptes", *, workbook: bool = False) -> StoredFile:
        name = validate_document(upload, workbook=workbook)
        relative = f"{directory}/{uuid4()}{Path(name).suffix}"
        path = self.open_path(relative)
        checksum = hashlib.sha256()
        size = 0

        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.open("xb") as output:
                path.chmod(0o600)
                while chunk := upload.file.read(256 * 1024):
                    size += len(chunk)
                    if size > MAX_FILE_SIZE:
                        raise FileError("Un document ne peut pas dépasser 20 Mio.")
                    checksum.update(chunk)
                    output.write(chunk)
        except FileError:
            path.unlink(missing_ok=True)
            raise
        except OSError as error:
            path.unlink(missing_ok=True)
            raise FileError("Le document n’a pas pu être conservé.") from error

        return StoredFile(name, relative, checksum.hexdigest(), size)
