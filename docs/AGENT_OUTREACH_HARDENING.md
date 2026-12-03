# Agent Mode delivery hardening

The stack is unchanged: React/Vite on Vercel; FastAPI on Render; Firebase Auth, MongoDB and the current Gmail/Calendar OAuth grants. The reviewed-outreach worker uses MongoDB and can run inside the existing FastAPI service. No Redis, external message broker, database migration or paid service is required to try the design. A [free Render web service](https://render.com/docs/free) may still sleep, so do not promise continuous delivery; a dedicated Render worker can use the exact same code later.

## Review and delivery API

- POST /api/agent/campaigns/{campaign}/batches/preview stores a short-lived, owner-scoped snapshot of the actual messages and attachment version. It accepts up to 20 distinct drafts. Capacity is the smaller of remaining hourly and daily limits; overflow is not queued or scheduled.
- POST /api/agent/batches/{id}/approve uses the exact preview fingerprint. It rechecks the snapshot, current sender, résumé, and capacity, then atomically records explicit approval. Repeating the request does not dispatch extra mail. Expired or changed previews require a new review. No Gmail call happens in this endpoint.
- GET /api/agent/batches/{id} returns delivery progress; GET /api/agent/campaigns/{campaign}/batches returns recent approved/terminal summaries. POST /api/agent/batches/{id}/cancel cancels an unclaimed batch.
- The worker claims a batch using a MongoDB lease. It rechecks the official listing and its recipient, the approved draft revision, the sender, résumé attachment and suppression state before delivery. Removed, changed, or unverifiable openings do not send. Per-user counters still enforce delivery limits when capacity changes between preview and delivery.
- Review browser status after an interruption. In-flight messages with an unknown outcome are never retried automatically. Check Gmail Sent before resolving; unread or unavailable Gmail data must not be interpreted as proof the email was not sent.
- The legacy inline batch send returns 410. The worker does not fall back to it.
- Campaign discovery persists the latest results (expires after seven days). Restored results are explicitly labeled as a past search; delivery always checks the official source again.
- The employer-site list has separate Mark as applied / Undo controls. This records a user action; it never submits employer forms or marks a click as applied.

## Data handling

Keep existing résumé credentials and encryption keys. New uploads encrypt original bytes and extracted text. A résumé version is pinned to the exact reviewed batch. Deletion or replacement revokes the old version for unsent items and removes résumé-derived message bodies from associated drafts and queues; it cannot retract an in-flight operation or delete copies already at Gmail, the recipient, or the AI provider. Historical records without an explicit résumé version cannot reliably be linked to a removed upload. Obvious contact details are removed from résumé text before sending it to the draft model; this is not anonymization.

## Rollout

1. Deploy to a non-production environment with test-only credentials and test data. Leave AGENT_OUTREACH_WORKER_ENABLED=false initially. Check draft, discovery, website tracking, and revision rejection independently.
2. Enable AGENT_OUTREACH_WORKER_ENABLED=true and AGENT_OUTREACH_WORKER_MODE=inprocess on the existing staging FastAPI instance. Keep scheduled-email authorization separate and unchanged.
3. Verify mock Gmail scenarios (large batch, partial response, cap drift, resume delete, edit after preview, duplicate approvals, interruption and cross-account isolation). Separately, before a public rollout, run one narrowly scoped live Gmail test only after the owner approves the exact test sender, destination and attachment. Never use an employer or the owner's actual résumé for this test.
4. For production activation, verify current Google OAuth consent/verification and the approved delivery limits. There is no need to merge separate Gmail and Calendar grants. To pause, switch AGENT_OUTREACH_WORKER_ENABLED=false and restart; do not re-enable a direct-send fallback. An approved batch that misses its dispatch window must be reviewed again.
5. If always-on processing is needed later, configure the web service and an explicitly approved Render worker with AGENT_OUTREACH_WORKER_MODE=standalone. The worker start command is python -m outreach_worker_main from backend/. Use the same database, encryption key, OAuth/worker settings. Do not run both deployment modes against the same production data intentionally; leases still guard overlapping instances during deploy.

No payment behavior or plan was changed.
