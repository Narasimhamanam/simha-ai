"""Résumé upload, storage, text extraction, and deletion.

Supported formats: PDF (.pdf), DOCX (.docx), plain text (.txt).
Max size: 5 MB.  Storage is owner-scoped (by Firebase uid).
Résumé *contents* (extracted text) must never be logged.
"""
import asyncio
import datetime
import io
import logging
from pathlib import PurePosixPath
from typing import Optional
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, UploadFile
from pymongo.errors import DuplicateKeyError, PyMongoError

from database import _get_db
from services.encryption import _derive_key

ALLOWED_TYPES = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "text/plain": "txt",
}
ALLOWED_EXTENSIONS = {"pdf", "docx", "txt"}
MAX_RESUME_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_EXTRACTED_CHARS = 60_000  # Bound ciphertext for text from compressed documents.
_REDACTED = "[Removed after résumé deletion]"
_LOG = logging.getLogger(__name__)
_UNCHECKED_VERSION = object()


def _cipher() -> Fernet:
    try:
        return Fernet(_derive_key())
    except (TypeError, ValueError, RuntimeError) as exc:
        raise HTTPException(503, "Résumé encryption is unavailable. Try again later.") from exc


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
    return text[:MAX_EXTRACTED_CHARS]


def _collection():
    db = _get_db()
    if db is None:
        raise HTTPException(503, "Resume storage is unavailable.")
    return db.agent_resumes


async def upload_resume(
    file: UploadFile, uid: str, *, expected_active_version: str | None | object = _UNCHECKED_VERSION,
) -> dict:
    """Store a résumé, optionally rejecting a stale confirmed active version."""
    fmt = _validate_file(file)
    cipher = _cipher()
    raw = await file.read(MAX_RESUME_BYTES + 1)
    if len(raw) > MAX_RESUME_BYTES:
        raise HTTPException(413, "Résumé exceeds the 5 MB size limit.")
    text = await asyncio.to_thread(_extract_text, raw, fmt)
    attachment, extracted = await asyncio.to_thread(
        lambda: (cipher.encrypt(raw), cipher.encrypt(text.encode("utf-8"))),
    )
    now = datetime.datetime.now(datetime.timezone.utc)
    col = _collection()
    fields = {
        "userId": uid,
        "fileName": (PurePosixPath((file.filename or "").replace("\\", "/")).name
                     .replace("\r", "").replace("\n", "")[:200]) or f"resume.{fmt}",
        "fileSize": len(raw),
        "format": fmt,
        "extractedLength": len(text),
        "encryptedExtractedText": extracted,
        "uploadedAt": now,
        "attachmentVersion": uuid4().hex,
        "encryptedAttachment": attachment,
    }
    projection = {"_id": 1, "attachmentVersion": 1, "deletePending": 1, "retiredVersions": 1}
    prior = await col.find_one({"userId": uid}, projection)
    if expected_active_version is not _UNCHECKED_VERSION and (
        (prior or {}).get("deletePending") or (prior or {}).get("attachmentVersion") != expected_active_version
    ):
        raise HTTPException(409, "The active résumé changed. Refresh and confirm the replacement again.")
    if prior and prior.get("deletePending"):
        # The owner already requested deletion. Finish that specific version's
        # interrupted cleanup; never reinterpret an upload as a new deletion.
        await _finish_resume_deletion(col, uid, prior, now)
        prior = await col.find_one({"userId": uid}, projection)
        if prior:
            raise HTTPException(409, "The résumé changed during upload. Refresh and try again.")
    try:
        if prior:
            record_id = prior["_id"]
            old_version = prior.get("attachmentVersion")
            condition = {"_id": record_id, "userId": uid, "attachmentVersion": old_version,
                         "deletePending": {"$ne": True}}
            update = {"$set": fields, "$unset": {"extractedText": ""}}
            if old_version:
                # Atomically revoke the old version and remember its ID even
                # when payload cleanup fails or this process is interrupted.
                update["$addToSet"] = {"retiredVersions": old_version}
            changed = await col.update_one(condition, update)
            if not changed.matched_count:
                raise HTTPException(409, "The résumé changed during upload. Refresh and try again.")
        else:
            record_id = uuid4().hex
            await col.insert_one({"_id": record_id, **fields})
    except DuplicateKeyError as exc:
        raise HTTPException(409, "The résumé changed during upload. Refresh and try again.") from exc
    if prior:
        # Old attachments are already inaccessible. On transient Mongo
        # failures keep IDs only; a subsequent upload/delete retries redaction.
        retired = set(prior.get("retiredVersions") or [])
        if old_version:
            retired.add(old_version)
        try:
            for version in retired:
                await _redact_outreach(_get_db(), uid, version, now)
                await col.update_one({"_id": record_id, "userId": uid}, {"$pull": {"retiredVersions": version}})
        except PyMongoError:
            _LOG.warning("Deferred cleanup of a retired résumé version")
    return {
        "id": record_id,
        "fileName": fields["fileName"],
        "fileSize": fields["fileSize"],
        "format": fields["format"],
        "extractedLength": fields["extractedLength"],
        "uploadedAt": now.isoformat(),
        "attachmentVersion": fields["attachmentVersion"],
    }


async def get_resume_text(uid: str, expected_version: str | None = None) -> Optional[str]:
    """Return the extracted text for the owner's résumé, or None."""
    col = _collection()
    condition = {"userId": uid, "deletePending": {"$ne": True}}
    if expected_version is not None:
        condition["attachmentVersion"] = expected_version
    doc = await col.find_one(condition, {"extractedText": 1, "encryptedExtractedText": 1})
    if not doc:
        return None
    if "encryptedExtractedText" in doc:
        try:
            plain = await asyncio.to_thread(_cipher().decrypt, doc["encryptedExtractedText"])
            return plain.decode("utf-8")
        except (InvalidToken, TypeError, UnicodeError) as exc:
            raise HTTPException(503, "Cannot load the résumé text for drafting.") from exc
    return doc.get("extractedText")


async def get_resume_meta(uid: str) -> Optional[dict]:
    """Return metadata for the owner's résumé (no text)."""
    col = _collection()
    doc = await col.find_one(
        {"userId": uid, "deletePending": {"$ne": True}},
        {"fileName": 1, "fileSize": 1, "format": 1, "attachmentVersion": 1, "extractedLength": 1, "uploadedAt": 1},
    )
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
    doc = await _collection().find_one(
        {"userId": uid, "attachmentVersion": version, "deletePending": {"$ne": True}},
        {"encryptedAttachment": 1, "fileName": 1, "format": 1},
    )
    mime = next((key for key, fmt in ALLOWED_TYPES.items() if fmt == (doc or {}).get("format")), None)
    if not doc or not doc.get("encryptedAttachment") or not mime:
        raise HTTPException(409, "The reviewed résumé is no longer available. Regenerate and review new drafts.")
    try:
        raw = await asyncio.to_thread(_cipher().decrypt, doc["encryptedAttachment"])
    except (InvalidToken, TypeError) as exc:
        raise HTTPException(503, "Cannot load the reviewed résumé. No message was sent.") from exc
    return raw, doc["fileName"], mime


async def _redact_outreach(db, uid: str, version: str, now: datetime.datetime) -> None:
    owner_version = {"userId": uid, "resumeVersion": version}
    queue_version = {"userId": uid, "$or": [
        {"metadata.resumeVersion": version}, {"metadata.privacyResumeVersion": version},
    ]}
    await db.agent_outreach_batches.update_many(
        {**owner_version, "status": {"$in": ["previewed", "approved", "paused"]}},
        {"$set": {"status": "cancelled", "resumeRevoked": True, "cancelReason": "Résumé deleted", "updatedAt": now}},
    )
    await db.agent_send_queue.update_many(
        {**queue_version, "status": {"$in": ["queued", "scheduled", "pending"]}},
        {"$set": {"status": "cancelled", "lastError": "Résumé deleted", "updatedAt": now}},
    )
    # A delivery already in flight may finish; keep its state and provider metadata.
    # Redaction must never revert a terminal result or overwrite a worker's state.
    await db.agent_drafts.update_many(
        {**owner_version, "status": {"$in": ["Drafted", "Approved"]}},
        {"$set": {"status": "Skipped", "recipientVerified": False}, "$inc": {"revision": 1}},
    )
    await db.agent_drafts.update_many(
        owner_version,
        {"$set": {"subject": _REDACTED, "body": _REDACTED, "resumeRedactedAt": now},
         "$unset": {"approvedSubject": "", "approvedBody": "", "resumeFileName": ""}},
    )
    await db.agent_send_queue.update_many(
        queue_version,
        {"$set": {"subject": _REDACTED, "body": _REDACTED, "resumeRedactedAt": now}},
    )
    await db.agent_outreach_batches.update_many(
        {**owner_version, "items.0": {"$exists": True}},
        {"$set": {"items.$[].subject": _REDACTED, "items.$[].body": _REDACTED, "resumeRevoked": True, "resumeRedactedAt": now},
         "$unset": {"resumeFileName": ""}},
    )


async def _finish_resume_deletion(col, uid: str, doc: dict, now: datetime.datetime) -> None:
    version = doc.get("attachmentVersion")
    removals = set(doc.get("retiredVersions") or [])
    if version:
        removals.add(version)
    for retired in removals:
        await _redact_outreach(_get_db(), uid, retired, now)
    await col.delete_one({
        "_id": doc["_id"], "userId": uid, "attachmentVersion": version, "deletePending": True,
    })


async def delete_resume(uid: str) -> bool:
    """Immediately revoke the file, then redact content tied to its version.

    Keep a metadata-only tombstone until cleanup succeeds so a failed cleanup is
    safe to retry and cannot accidentally affect a replacement upload.
    This cannot recall mail already sent or interrupt a network request in flight.
    """
    col = _collection()
    doc = await col.find_one({"userId": uid}, {"_id": 1, "attachmentVersion": 1, "deletePending": 1, "retiredVersions": 1})
    if not doc:
        return False
    version = doc.get("attachmentVersion")
    now = datetime.datetime.now(datetime.timezone.utc)
    identity = {"_id": doc["_id"], "userId": uid, "attachmentVersion": version}
    if not doc.get("deletePending"):
        result = await col.update_one(
            identity,
            {"$set": {"deletePending": True},
             "$unset": {"encryptedAttachment": "", "encryptedExtractedText": "", "extractedText": "", "fileName": ""}},
        )
        if not result.matched_count:
            raise HTTPException(409, "The résumé changed during deletion. Refresh and try again.")
    await _finish_resume_deletion(col, uid, doc, now)
    return True
