"""Résumé upload, storage, text extraction, and deletion.

Supported formats: PDF (.pdf), DOCX (.docx), plain text (.txt).
Max size: 5 MB.  Storage is owner-scoped (by Firebase uid).
Résumé *contents* (extracted text) must never be logged.
"""
import asyncio
import datetime
import io
import os
from pathlib import PurePosixPath

from cryptography.fernet import Fernet, InvalidToken
from services.encryption import _derive_key
from typing import Optional
from uuid import uuid4

from fastapi import HTTPException, UploadFile

from database import _get_db

ALLOWED_TYPES = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "text/plain": "txt",
}
ALLOWED_EXTENSIONS = {"pdf", "docx", "txt"}
MAX_RESUME_BYTES = 5 * 1024 * 1024  # 5 MB


def _validate_file(file: UploadFile) -> str:
    """Validate file extension and MIME type; return normalized format."""
    filename = file.filename or ""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    content_type = (file.content_type or "").split(";")[0].strip().lower()

    if ext and ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            422,
            f"Unsupported file extension '.{ext}'. Upload a PDF, DOCX, or TXT file.",
        )

    mime_fmt = ALLOWED_TYPES.get(content_type)
    if content_type and content_type != "application/octet-stream" and not mime_fmt:
        raise HTTPException(
            422,
            f"Unsupported file type ({content_type}). Upload a PDF, DOCX, or TXT file.",
        )

    fmt = mime_fmt or (ext if ext in ALLOWED_EXTENSIONS else None)
    if not fmt:
        raise HTTPException(422, "Unsupported file type. Upload a PDF, DOCX, or TXT file.")
    if ext and mime_fmt and ext != mime_fmt:
        raise HTTPException(422, "File extension does not match file content type.")
    return fmt


def _validate_magic(raw: bytes, fmt: str) -> None:
    """Basic header check to reject disguised non-document files."""
    if fmt == "pdf" and not raw.lstrip().startswith(b"%PDF-"):
        raise HTTPException(422, "Invalid PDF file header.")
    if fmt == "docx" and not raw.startswith(b"PK"):
        raise HTTPException(422, "Invalid DOCX file header.")


def _extract_text(raw: bytes, fmt: str) -> str:
    """Extract plain text from raw file bytes. Raises HTTPException(422) on failure."""
    _validate_magic(raw, fmt)
    try:
        if fmt == "pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw))
            pages = [p.extract_text() or "" for p in reader.pages]
            text = "\n\n".join(pages).strip()
        elif fmt == "docx":
            import docx2txt
            text = docx2txt.process(io.BytesIO(raw)).strip()
        elif fmt == "txt":
            if b"\x00" in raw:
                raise ValueError("Binary content in text file")
            text = raw.decode("utf-8").strip()
        else:
            raise ValueError(f"Unsupported format: {fmt}")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(422, f"Text extraction failed: {type(exc).__name__}") from exc

    if not text or len(text) < 20:
        raise HTTPException(422, "The uploaded file contains too little readable text.")
    return text


def _collection():
    db = _get_db()
    if db is None:
        raise HTTPException(503, "Resume storage is unavailable.")
    return db.agent_resumes


async def upload_resume(file: UploadFile, uid: str) -> dict:
    """Store a résumé and return metadata (never the extracted text)."""
    fmt = _validate_file(file)
    raw = await file.read(MAX_RESUME_BYTES + 1)
    if len(raw) > MAX_RESUME_BYTES:
        raise HTTPException(413, "Résumé exceeds the 5 MB size limit.")
    text = await asyncio.to_thread(_extract_text, raw, fmt)
    now = datetime.datetime.now(datetime.timezone.utc)
    col = _collection()
    fields = {
        "userId": uid,
        "fileName": (PurePosixPath((file.filename or "").replace("\\", "/")).name
                     .replace("\r", "").replace("\n", "")[:200]) or f"resume.{fmt}",
        "fileSize": len(raw),
        "format": fmt,
        "extractedLength": len(text),
        "extractedText": text,
        "uploadedAt": now,
        "attachmentVersion": uuid4().hex if os.getenv("SECRET_KEY") else None,
        "encryptedAttachment": (await asyncio.to_thread(Fernet(_derive_key()).encrypt, raw)
                                if os.getenv("SECRET_KEY") else None),
    }
    await col.update_one(
        {"userId": uid},
        {"$set": fields, "$setOnInsert": {"_id": uuid4().hex}},
        upsert=True,
    )
    saved = await col.find_one({"userId": uid}, {"extractedText": 0, "encryptedAttachment": 0})
    return {
        "id": saved["_id"] if saved else "",
        "fileName": fields["fileName"],
        "fileSize": fields["fileSize"],
        "format": fields["format"],
        "extractedLength": fields["extractedLength"],
        "uploadedAt": now.isoformat(),
        "attachmentVersion": fields["attachmentVersion"],
    }


async def get_resume_text(uid: str) -> Optional[str]:
    """Return the extracted text for the owner's résumé, or None."""
    col = _collection()
    doc = await col.find_one({"userId": uid}, {"extractedText": 1})
    return doc["extractedText"] if doc else None


async def get_resume_meta(uid: str) -> Optional[dict]:
    """Return metadata for the owner's résumé (no text)."""
    col = _collection()
    doc = await col.find_one({"userId": uid}, {"extractedText": 0, "encryptedAttachment": 0})
    if not doc:
        return None
    return {
        "id": doc["_id"],
        "fileName": doc.get("fileName", ""),
        "fileSize": doc.get("fileSize", 0),
        "format": doc.get("format", ""),
        "attachmentVersion": doc.get("attachmentVersion"),
        "extractedLength": doc.get("extractedLength", 0),
        "uploadedAt": doc["uploadedAt"].isoformat() if isinstance(doc.get("uploadedAt"), datetime.datetime) else "",
    }


async def get_resume_attachment(uid: str, version: str) -> tuple[bytes, str, str]:
    """Load only the exact approved version; never silently replace an attachment."""
    doc = await _collection().find_one({"userId": uid, "attachmentVersion": version},
                                       {"encryptedAttachment": 1, "fileName": 1, "format": 1})
    mime = next((key for key, fmt in ALLOWED_TYPES.items() if fmt == (doc or {}).get("format")), None)
    if not doc or not doc.get("encryptedAttachment") or not mime:
        raise HTTPException(409, "The reviewed résumé is no longer available. Regenerate and review new drafts.")
    try:
        raw = await asyncio.to_thread(Fernet(_derive_key()).decrypt, doc["encryptedAttachment"])
    except (InvalidToken, RuntimeError) as exc:
        raise HTTPException(503, "Cannot load the reviewed résumé. No message was sent.") from exc
    return raw, doc["fileName"], mime


async def delete_resume(uid: str) -> bool:
    """Delete the owner's résumé. Returns True if deleted."""
    col = _collection()
    result = await col.delete_one({"userId": uid})
    return result.deleted_count > 0
