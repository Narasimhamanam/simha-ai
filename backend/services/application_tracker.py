"""Own-account read model for applications, with separately stored user-reported statuses."""

import asyncio
import csv
import io
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

SOURCE_LIMIT = 200
FOLLOW_UP_DAYS = 7
STAGE_HISTORY_LIMIT = 20
FOLLOW_UP_ALLOWED_STAGES = {None, "applied"}
MANUAL_STAGES = {
    "shortlisted", "applied", "replied", "interviewed", "rejected", "offered",
}
EMAIL_STAGES = {
    "sent": "accepted_by_gmail",
    "queued": "queued",
    "scheduled": "queued",
    "sending": "sending",
    "failed": "failed",
    "review": "needs_review",
    "cancelled": "cancelled",
}
PORTAL_PROJECTION = {
    "_id": 1, "campaignId": 1, "title": 1, "name": 1, "url": 1, "appliedAt": 1,
}
EMAIL_PROJECTION = {
    "_id": 1, "campaignId": 1, "status": 1, "createdAt": 1, "sentAt": 1,
    "metadata.company": 1, "metadata.listingTitle": 1, "metadata.listingUrl": 1,
    "metadata.resumeVersion": 1, "resumeVersion": 1, "outreachBatchId": 1, "draftId": 1,
}


def now_utc():
    return datetime.now(timezone.utc)


def aware(value):
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def safe_web_url(value):
    if not isinstance(value, str) or not value or len(value) > 2048:
        return ""
    if any(c.isspace() or ord(c) < 32 for c in value) or "\\" in value:
        return ""
    try:
        url = urlsplit(value)
        # Reject username/password, invalid ports, and hostless links.
        if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None or url.password is not None:
            return ""
        if url.port is not None and url.port not in {80, 443}:
            return ""
    except ValueError:
        return ""
    return value


def email_record(row, draft=None):
    metadata = {**(draft or {}), **(row.get("metadata") or {})}
    return {
        "id": f"email:{row['_id']}",
        "channel": "email",
        "campaignId": row.get("campaignId"),
        "company": metadata.get("company") or "Email application",
        "title": metadata.get("listingTitle") or "Unspecified opening",
        "url": safe_web_url(metadata.get("listingUrl")),
        "deliveryStatus": EMAIL_STAGES.get(row.get("status"), "unknown"),
        "appliedAt": aware(row.get("sentAt")) if row.get("status") == "sent" else None,
        "observedAt": aware(row.get("createdAt")),
        "resumeVersion": row.get("resumeVersion") or metadata.get("resumeVersion"),
    }


def portal_record(row):
    return {
        "id": f"portal:{row['_id']}",
        "channel": "portal",
        "campaignId": row.get("campaignId"),
        "company": row.get("name") or "Portal application",
        "title": row.get("title") or "Unspecified opening",
        "url": safe_web_url(row.get("url")),
        "deliveryStatus": "reported_applied_on_portal",
        "appliedAt": aware(row.get("appliedAt")),
        "observedAt": aware(row.get("appliedAt")),
        "resumeVersion": None,
    }


def manual_record(row):
    return {
        "id": row["_id"],
        "channel": "manual",
        "campaignId": None,
        "company": row["company"],
        "title": row["title"],
        "url": safe_web_url(row.get("url")),
        "deliveryStatus": "not_verified_by_simha",
        "appliedAt": None,
        "observedAt": aware(row.get("createdAt")),
        "resumeVersion": None,
    }


def present_record(base, override, now):
    base = dict(base)
    stage = override.get("stage")
    base["manualStage"] = stage if stage in MANUAL_STAGES else None
    base["stageUpdatedAt"] = aware(override.get("stageUpdatedAt") or override.get("updatedAt")) if base["manualStage"] else None
    history = override.get("stageHistory") or []
    base["stageHistory"] = [
        {"from": change.get("from"), "to": change["to"], "at": aware(change.get("at"))}
        for change in history[-STAGE_HISTORY_LIMIT:]
        if isinstance(change, dict) and change.get("to") in MANUAL_STAGES
    ]
    base["manualAppliedAt"] = aware(override.get("manualAppliedAt"))
    if not base["appliedAt"]:
        base["appliedAt"] = base["manualAppliedAt"]
    base["canSetFollowUp"] = bool(base["appliedAt"] and base["manualStage"] in FOLLOW_UP_ALLOWED_STAGES)
    base["followUpReminderAt"] = aware(override.get("followUpReminderAt")) if base["canSetFollowUp"] else None
    if base["canSetFollowUp"]:
        due = base["appliedAt"] + timedelta(days=FOLLOW_UP_DAYS)
        base["suggestedFollowUpAt"] = due
        base["followUpDue"] = due <= now
    else:
        base["suggestedFollowUpAt"] = None
        base["followUpDue"] = False
    return base


async def _recent(collection, predicate, projection, order):
    return await collection.find(predicate, projection).sort(
        [(order, -1), ("_id", -1)]
    ).limit(SOURCE_LIMIT + 1).to_list(SOURCE_LIMIT + 1)


def _counts(records, now):
    cutoff = now - timedelta(days=7)
    recent = lambda date: date is not None and cutoff <= date <= now
    stages = Counter(row["manualStage"] for row in records if row["manualStage"])
    return {
        "periodDays": 7,
        "trackedInView": len(records),
        "gmailAcceptedInPeriod": sum(row["deliveryStatus"] == "accepted_by_gmail" and recent(row["appliedAt"]) for row in records),
        "portalReportedInPeriod": sum(row["deliveryStatus"] == "reported_applied_on_portal" and recent(row["appliedAt"]) for row in records),
        "manuallyMarkedAppliedInPeriod": sum(row["channel"] == "manual" and recent(row["manualAppliedAt"]) for row in records),
        "currentReportedStagesInView": dict(stages),
    }


async def dashboard(db, uid, now=None):
    now = now or now_utc()
    # Do not select full draft/queue payloads: only application provenance, never message text or addresses.
    email, portal, manual, drafts = await asyncio.gather(
        _recent(db.agent_send_queue, {"userId": uid, "channel": "email", "outreachBatchId": {"$type": "string"}},
                EMAIL_PROJECTION, "createdAt"),
        _recent(db.agent_website_applications, {"userId": uid}, PORTAL_PROJECTION, "appliedAt"),
        _recent(db.agent_application_tracking, {"userId": uid, "kind": "manual"},
                {"userId": 0}, "updatedAt"),
        _recent(db.agent_drafts, {"userId": uid, "publishedApplication": True, "recipientVerified": True,
                                "status": {"$in": ["Drafted", "Approved"]}},
                {"_id": 1, "campaign": 1}, "createdAt"),
    )
    draft_ids = list({row["draftId"] for row in email[:SOURCE_LIMIT] if row.get("draftId")})
    draft_keys = {"_id": 1, "company": 1, "listingTitle": 1, "listingUrl": 1}
    linked = {}
    if draft_ids:
        matches = await db.agent_drafts.find(
            {"userId": uid, "_id": {"$in": draft_ids}}, draft_keys
        ).to_list(len(draft_ids))
        linked = {draft["_id"]: draft for draft in matches}
    rows = [email_record(row, linked.get(row.get("draftId"))) for row in email[:SOURCE_LIMIT]]
    rows += [portal_record(row) for row in portal[:SOURCE_LIMIT]]
    rows += [manual_record(row) for row in manual[:SOURCE_LIMIT]]
    ids = [row["id"] for row in rows if row["channel"] != "manual"]
    overrides = {row["_id"]: row for row in manual[:SOURCE_LIMIT]}
    if ids:
        found = await db.agent_application_tracking.find(
            {"userId": uid, "_id": {"$in": ids}, "kind": "source"}, {"userId": 0}
        ).to_list(len(ids))
        overrides.update({row["_id"]: row for row in found})
    rows = [present_record(row, overrides.get(row["id"], {}), now) for row in rows]
    rows.sort(key=lambda row: (
        row["stageUpdatedAt"] or row["appliedAt"] or row["observedAt"] or datetime.min.replace(tzinfo=timezone.utc),
        row["id"],
    ), reverse=True)
    inbox = Counter(row["campaign"] for row in drafts[:SOURCE_LIMIT] if row.get("campaign"))
    return {"applications": rows,
            "approvalInbox": [{"campaignId": campaign, "preparedDraftCount": count}
                              for campaign, count in sorted(inbox.items())],
            "summary": _counts(rows, now),
            "applicationsTruncated": any(len(source) > SOURCE_LIMIT for source in (email, portal, manual)),
            "approvalInboxTruncated": len(drafts) > SOURCE_LIMIT}


async def owned_source(db, uid, record_id):
    kind, sep, key = record_id.partition(":")
    if not sep or not key:
        return None
    if kind == "email":
        row = await db.agent_send_queue.find_one(
            {"_id": key, "userId": uid, "channel": "email", "outreachBatchId": {"$type": "string"}},
            EMAIL_PROJECTION,
        )
        if not row:
            return None
        draft = await db.agent_drafts.find_one(
            {"_id": row["draftId"], "userId": uid},
            {"company": 1, "listingTitle": 1, "listingUrl": 1},
        ) if row.get("draftId") else None
        return email_record(row, draft)
    if kind == "portal":
        row = await db.agent_website_applications.find_one({"_id": key, "userId": uid}, PORTAL_PROJECTION)
        return portal_record(row) if row else None
    if kind == "manual":
        row = await db.agent_application_tracking.find_one({"_id": record_id, "userId": uid, "kind": "manual"})
        return manual_record(row) if row else None
    return None


def spreadsheet_text(value):
    if value is None:
        return ""
    text = value.isoformat() if isinstance(value, datetime) else str(value)
    # A tab/newline or formula prefix can become a cell expression in spreadsheets.
    return "'" + text if text[:1] in ("\t", "\r", "\n") or text.lstrip()[:1] in ("=", "+", "-", "@") else text


def proof_csv(rows):
    result = io.StringIO(newline="")
    out = csv.writer(result)
    out.writerow(("Company", "Opening", "Listing URL", "Channel", "Source status",
                  "Reported stage", "Applied or Gmail accepted at (UTC)", "Reported applied at (UTC)",
                  "Reported stage updated (UTC)", "Résumé version"))
    for row in rows:
        out.writerow(map(spreadsheet_text, (row["company"], row["title"], row["url"], row["channel"],
                     row["deliveryStatus"], row["manualStage"], row["appliedAt"], row["manualAppliedAt"],
                     row["stageUpdatedAt"], row["resumeVersion"])))
    return result.getvalue()
