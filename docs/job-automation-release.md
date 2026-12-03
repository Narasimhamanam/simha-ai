# Job automation release scope

This change builds on the existing Agent Mode workspace. It is not a promise
that every employer can be found, verified or applied to through Simha. Test
with synthetic approval data and controlled recipients before enabling any
new live traffic. Employer application submission and actual Gmail sending
remain separate from read-only verification.

| # | Job feature | Scope in this release |
|---|---|---|
| 1 | Opening recheck | On-demand exact lookup on supported official ATS boards. An inconclusive check is not a closed role. |
| 2 | Contact evidence | Published address evidence and mail-domain validation; uncertain sources are not sendable. |
| 3 | Email vs portal | Separate choices. An official listing without a published address remains portal-only. |
| 4 | Readiness | Checks Google sender, résumé, draft selection, capacity and recent successful worker activity. Does not certify host uptime. |
| 5 | Exact approval | Existing recipient and text review plus owner-only download of the exact, unexpired résumé. |
| 6 | Durable send queue | Recover untouched approved items within the approval window; no replay of uncertain Gmail calls. Always-on hosting is separate. |
| 7 | Duplicate guard | Existing per-owner recipient and role protections retained; discovery canonicalization reduces duplicate listings. |
| 8 | Honest delivery | Gmail acceptance, failed, uncertain and portal reports stay distinct. No inbox delivery claim. |
| 9 | Pause and stop | Pause individual queued approvals or stop unsent items across one campaign. Campaign resume requires fresh approval; it never revives old approvals. In-flight messages cannot be recalled. |
| 10 | Activity | Bounded campaign pause/resume and edit categories, batch lifecycle and tracker stage history. No old edit history is reconstructed. |
| 11 | India filters | Existing cities and optional evidence-based work mode, fresher, year, duration, deadline and paid internship filters. |
| 12 | Match explanations | Published match facts and private role guide, with evidence and explicit missing information. |
| 13 | Eligibility | Evidence-backed filter and profile explanations; no inferred hard requirements. |
| 14 | Freshness/deadlines | Opt-in workspace notices show known upcoming deadlines and new verified records from saved snapshots. No background searches, email, or push alerts. |
| 15 | Shortlist | Canonical official results preferred to duplicate tracker entries. Cross-board coverage is limited. |
| 16 | Risk signals | Explicit limited warnings tied to listing evidence, not a fraud determination. |
| 17 | Résumé versions | Owner-encrypted variants and tailored guidance. Explicitly activate a saved variant without downloading it. Each batch still uses one approved file. |
| 18 | ATS review | Inspect real extracted text and warnings for active files and supported variants. No claim about a specific employer ATS. |
| 19 | Grounded drafts | New verified discovery drafts use fixed wording and résumé-backed skill evidence without a provider call. Manual AI drafting and previously saved drafts are unchanged. |
| 20 | Portal assistant | Prepare and copy an editable answer. No external form autofill, attestation, CAPTCHA or submission. |
| 21 | Approval inbox | Tracker links to the campaign's exact approval flow, not a separate send bypass. |
| 22 | Application tracker | Owner-only combined queue, portal and manual job records with manual pipeline updates. |
| 23 | Replies | Manual status and note updates. No inbox permission or automated reading. |
| 24 | Follow-up | User-set in-app reminders and a copyable follow-up draft. Reminders stop when a later stage is recorded. No automatic messages. |
| 25 | Interview scheduling | Strict invite time extraction prefills the existing Calendar review form. No event or guest is created without confirmation. |
| 26 | Interview preparation | Grounded questions and skills for a selected saved role. |
| 27 | Saved searches/profiles | Private reusable filters and one-click role/city prefill. Explicitly insert a saved portfolio URL in an unapproved draft; save edits and approve separately. |
| 28 | Weekly application report | Workspace totals from documented tracked sources and dates. No speculative engagement claims or scheduled messages. |
| 29 | Best-jobs shortlist | On-demand from current user's verified saved snapshots; not a continuous discovery or push service. |
| 30 | Proof export | Owner-scoped, spreadsheet-safe CSV with available listing and application/source fields. |

See [production gates](production-release.md) for OAuth, billing, backups,
real provider capacity, uptime and rollback checks.
