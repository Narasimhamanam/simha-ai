"""Owner-controlled résumé PDF variants and local, evidence-only job preparation."""
import asyncio
import datetime as dt
import hashlib
import io
import re
from pathlib import PurePosixPath
from uuid import uuid4

from cryptography.fernet import InvalidToken
from fastapi import HTTPException, UploadFile
from pymongo.errors import DuplicateKeyError
from starlette.datastructures import Headers

from database import _get_db
from services.draft_generator import redact_contact_details
from services.job_research import find_skills
from services.resume import (
    MAX_RESUME_BYTES, _cipher, _extract_text, _validate_file, get_resume_meta, get_resume_text, upload_resume,
)

MAX_VARIANTS = 4
_FIELDS = {
    "label": 1, "fileName": 1, "fileSize": 1, "format": 1,
    "uploadedAt": 1, "version": 1,
}
_SECTIONS = {
    "skills": r"(?:technical )?skills|technologies|technical expertise",
    "experience": r"(?:work |professional |relevant )?experience|employment|internships?",
    "projects": r"(?:selected |academic |personal )?projects|portfolio",
    "education": r"education|academic background|qualifications",
}
_WEB_LABEL = re.compile(r"(?:https?://|www\.)[^\s<>]+", re.I)
_PROJECT_ACTION = re.compile(
    r"\b(built|created|designed|implemented|developed|deployed|trained|tested|maintained|optimized|evaluated|integrated)\b",
    re.I,
)
_UNCERTAIN_CLAIM = re.compile(r"\b(?:no|not|without|learning|aspiring|coursework only|beginner|instead of|planning|want to learn|didn.t)\b", re.I)
_UNTRUSTED_LINE = re.compile(r"ignore|instruction|prompt|system message|assistant\s*:", re.I)
_URL_FRAGMENT = re.compile(r"(?:https?://|www\.)\s*(?:$|[\r\n])", re.I)


def _collection():
    db = _get_db()
    if db is None:
        raise HTTPException(503, "Résumé variant storage is unavailable.")
    return db.agent_resume_variants


def _owner_slot(uid: str, slot: int) -> str:
    # The default unique _id index bounds simultaneous uploads without quotas or a migration.
    return hashlib.sha256(f"simha-resume-variant:{uid}:{slot}".encode()).hexdigest()


def _owned(uid: str, **extra) -> dict:
    return {"_id": {"$in": [_owner_slot(uid, slot) for slot in range(MAX_VARIANTS)]},
            "userId": uid, **extra}


def _public(row: dict) -> dict:
    return {key: row[key] for key in _FIELDS if key in row}


async def list_variants(uid: str) -> list[dict]:
    rows = await _collection().find(_owned(uid), _FIELDS).sort("uploadedAt", -1).to_list(MAX_VARIANTS)
    return [_public(row) for row in rows]


def _pdf_filename(value: str) -> str:
    basename = PurePosixPath(value.replace("\\", "/")).name
    name = "".join(char for char in basename if char.isprintable())
    if not name:
        return "resume.pdf"
    if name.casefold().endswith(".pdf"):
        return name[:-4][:176] + name[-4:]
    return name[:176] + ".pdf"


async def upload_variant(uid: str, label: str, file: UploadFile) -> dict:
    label = " ".join(label.split())
    if not 1 <= len(label) <= 80:
        raise HTTPException(422, "Enter a label of up to 80 characters.")
    if _validate_file(file) != "pdf":
        raise HTTPException(422, "Résumé variants must be PDF files.")
    raw = await file.read(MAX_RESUME_BYTES + 1)
    if len(raw) > MAX_RESUME_BYTES:
        raise HTTPException(413, "Résumé exceeds the 5 MB size limit.")
    extracted = await asyncio.to_thread(_extract_text, raw, "pdf")
    cipher = _cipher()
    encrypted_file, encrypted_text = await asyncio.to_thread(
        lambda: (cipher.encrypt(raw), cipher.encrypt(extracted.encode("utf-8")))
    )
    filename = _pdf_filename(file.filename or "")
    version = uuid4().hex  # Unique on every upload; slot reuse cannot affect existing URLs.
    row = {"userId": uid, "label": label, "fileName": filename, "fileSize": len(raw),
           "format": "pdf", "uploadedAt": dt.datetime.now(dt.timezone.utc), "version": version,
           "encryptedFile": encrypted_file, "encryptedText": encrypted_text}
    col = _collection()
    for slot in range(MAX_VARIANTS):
        try:
            await col.insert_one({"_id": _owner_slot(uid, slot), **row})
        except DuplicateKeyError:
            continue
        return _public(row)
    raise HTTPException(409, f"Save up to {MAX_VARIANTS} variants. Delete one before uploading another.")


async def _variant(uid: str, version: str, field: str) -> tuple[dict, bytes]:
    row = await _collection().find_one(_owned(uid, version=version), {field: 1, **_FIELDS})
    if not row:
        raise HTTPException(404, "Résumé variant not found.")
    try:
        payload = await asyncio.to_thread(_cipher().decrypt, row[field])
    except (InvalidToken, TypeError, KeyError) as exc:
        raise HTTPException(503, "Could not open the saved résumé variant.") from exc
    return row, payload


async def get_variant_file(uid: str, version: str) -> tuple[dict, bytes]:
    return await _variant(uid, version, "encryptedFile")


async def activate_variant(uid: str, version: str, *, expected_active_version: str | None) -> dict:
    row, raw = await get_variant_file(uid, version)
    # Reuse active upload's encryption, attachment versioning, and retirement.
    # Never re-point an existing approval at file bytes the user has not reviewed.
    with io.BytesIO(raw) as payload:
        upload = UploadFile(filename=_pdf_filename(row["fileName"]), file=payload,
                            headers=Headers({"content-type": "application/pdf"}))
        return await upload_resume(upload, uid, expected_active_version=expected_active_version)


async def delete_variant(uid: str, version: str):
    result = await _collection().delete_one(_owned(uid, version=version))
    if not result.deleted_count:
        raise HTTPException(404, "Résumé variant not found.")


async def get_tool_resume(uid: str, version: str | None) -> tuple[dict, str]:
    if version:
        row, text = await _variant(uid, version, "encryptedText")
        return _public(row), text.decode("utf-8")
    meta = await get_resume_meta(uid)
    if not meta:
        raise HTTPException(404, "Upload a résumé first, or choose a saved variant.")
    text = await get_resume_text(uid, expected_version=meta.get("attachmentVersion"))
    if not text:
        raise HTTPException(409, "The selected résumé is no longer readable. Re-upload the original file.")
    # A legacy row without a version can still provide useful text review, but
    # the UI must not describe that as inspection of the actual current PDF.
    return meta, text


def ats_checks(text: str, meta: dict) -> dict:
    lines = text.splitlines()
    full_pdf = meta.get("format") == "pdf" and bool(meta.get("version") or meta.get("attachmentVersion"))
    sections = {
        key: any(re.fullmatch(pattern, line.strip(" \t:-—–"), re.I) for line in lines)
        for key, pattern in _SECTIONS.items()
    }
    warnings = []
    if not full_pdf:
        warnings.append("This is a text review, not a check of an attachable PDF.")
    if len(re.findall(r"\w+", text)) < 80:
        warnings.append("Very little text was extracted. Compare the preview to the PDF; scanned pages may need OCR.")
    if "\ufffd" in text or re.search(r"(?:\b[A-Za-z]\s+){8}", text):
        warnings.append("Some characters may be missing or spaced apart. Check the PDF’s text reading order.")
    for key in ("skills", "experience", "education"):
        if not sections[key]:
            warnings.append(f"No standard {key} heading detected. Review the extracted reading order and section labels.")
    if _URL_FRAGMENT.search(text):
        warnings.append("A URL may have been cut off at a line break. Check that your links work.")
    urls = list(dict.fromkeys(_WEB_LABEL.findall(text)))
    if not urls:
        warnings.append("No public portfolio or repository URL was detected in the extracted text.")
    return {"fileName": meta["fileName"], "format": meta["format"], "pdfTextAvailable": full_pdf,
            "sections": sections, "warnings": warnings, "textPreview": text[:20_000],
            "previewTruncated": len(text) > 20_000, "linkCount": len(urls),
            "limitations": "Checks extracted text only. No ATS score, visual-layout guarantee, or external link testing."}


def _clean_display(value: str, limit: int = 160) -> str:
    return " ".join(ch for ch in str(value).split() if ch.isprintable())[:limit]


def _evidence(text: str, skill: str) -> list[str]:
    safe = redact_contact_details(text[:45_000])
    return [
        line.strip(" \t•-")[:210] for line in safe.splitlines()
        if 20 <= len(line.strip()) <= 320 and skill in find_skills(line)
        and not _UNTRUSTED_LINE.search(line) and not _UNCERTAIN_CLAIM.search(line)
        and _PROJECT_ACTION.search(line)
    ][:2]


def role_skills_key(url: str, title: str) -> str:
    return hashlib.sha256(f"{len(url)}:{url}{title}".encode()).hexdigest()


def snapshot_role_skills(openings: list[dict]) -> dict[str, list[str]]:
    """Build a private fixed-vocabulary sidecar for explicitly requested role tools."""
    entries = {}
    for row in openings[:250]:
        url, title = row.get("url"), row.get("title")
        if not isinstance(url, str) or not isinstance(title, str) or not url or not title:
            continue
        skills = [
            skill for skill in (row.get("listingSkills") or [])[:80]
            if isinstance(skill, str) and skill in find_skills(skill)
        ]
        if skills:
            entries[role_skills_key(url, title)] = list(dict.fromkeys(skills))[:24]
    return entries


def build_role_guide(opening: dict, resume_text: str) -> dict:
    """No generative provider, remote fetch, or unsupported résumé claims."""
    role = _clean_display(opening.get("title") or "the role")
    employer = _clean_display(opening.get("name") or "your team")
    # The search snapshot deliberately excludes raw listing content. Only carry
    # forward the published skills that were actually available at discovery.
    known_public = opening.get("published_skills")
    requested = {str(s) for s in (known_public or opening.get("matched_skills", []))[:24]}
    documented = set(find_skills(resume_text))
    matches = sorted(requested & documented)
    gaps = sorted(requested - documented)[:8] if known_public else []
    proof = [{"skill": skill, "lines": _evidence(resume_text, skill)} for skill in matches][:6]
    supported = [item["skill"] for item in proof if item["lines"]]
    questions = [
        f"Which résumé project best demonstrates {skill}, and what part did you personally implement?"
        for skill in supported[:3]
    ]
    questions.extend([
        "What trade-off did you make on a project listed in your résumé? How did you check the result?",
        f"Why are you interested in the {role} role at {employer}?",
        "What does the hiring team expect in the first month, and how will success be measured?",
    ])
    observed = [f"Highlight the existing {x} example if it is relevant and accurate." for x in supported[:3]]
    if not observed:
        observed.append("Keep the résumé unchanged unless you can point to an existing project or experience that fits this role.")
    body = f"Hello hiring team,\n\nI’m applying for the {role} role at {employer}."
    if supported:
        skills = ", ".join(supported[:3])
        body += f" My résumé includes project or experience examples involving {skills}."
    body += (
        "\n\nI’ve attached my résumé for review. I’d welcome the opportunity to discuss how my experience fits the role.\n\n"
        "Thank you for your consideration."
    )
    return {
        "role": role, "company": employer, "sourceUrl": opening.get("url"), "observedSkills": matches,
        "evidence": proof, "requirementsToCheck": gaps,
        "tailoring": observed,
        "questions": questions,
        "draft": {"subject": f"Application: {role} at {employer}"[:200], "body": body},
        "limitations": "Based on the saved opening and the selected résumé. Unlisted skills are not inferred. The draft is not sent.",
    }
