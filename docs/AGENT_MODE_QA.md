# Agent Mode verification

Run from `backend/` with development dependencies installed:

```sh
python -m pytest -q
```

Run `npm test` and `npm run build` from `frontend/`. The API suite uses
an in-memory database and controlled external-provider responses. It does not
send messages, create live calendar events, verify production OAuth consent,
run the deployed queue worker, or charge anyone.

| Workflow | Automated coverage | Verify on a release deployment |
| --- | --- | --- |
| Access and campaigns | Paid-plan gating on representative routes; tenant isolation; consent required before campaign creation; persisted campaign list. | Test a free and a Pro account separately. Accept consent, select multiple Indian cities, create a campaign, reload, and check the selected cities and campaign. Check keyboard and mobile touch selection. |
| Company discovery | Tests cover public feed parsing, matching multiple cities and role, distinguishing internships from jobs, source links, no matches, and partial or total outages. | Search for **Software Developer** in multiple cities. Check role and location labels, source links, no-result handling, and that coverage is limited to the employer boards in the app. Results include no email addresses; manual recipients still require verification. |
| Résumé and draft generation | Rejects invalid extension/PDF header; sample TXT upload/extraction, metadata-only display, and deletion; generated preview receives résumé and campaign context and is not saved automatically. Saving starts in `Drafted` and does not send or queue anything. | Upload a synthetic résumé in PDF, DOCX, and TXT; use a known public company source. Generate a draft with the deployed model, check it against the résumé, then delete the résumé and check generation asks for one. |
| Draft review and follow-up | Unverified recipient approval rejected, edits require reapproval, follow-up is a fresh unverified draft; manual send rejects an unapproved draft. | Verify the source, review, edit, and approve a synthetic draft. Check the UI shows the correct state on reload and does not send on approval alone. |
| Templates and suppressions | Create/list/delete with owner isolation; normalization/deduplication of suppression emails; suppression blocks draft creation. | Use and remove a template; suppress a controlled test address and check the UI explains why draft creation is blocked. |
| Gmail and Calendar | Capability flags with missing environment configuration; fail-closed OAuth, mocked Gmail token exchange and encryption; unreviewed Calendar request never calls provider, reviewed request passes exact details; existing Calendar request ID returns cached event. | Use dedicated QA accounts for Google consent, cancel/reconnect/disconnect, and confirm scopes. Only with approval, send one email to a controlled mailbox and create one private event with no guests. |
| Queue and scheduled email | Idempotency, uncertain outcome and retry guard, mocked due worker, daily India-time cap. | Check deployed worker/feature flags and persisted state in a controlled environment. Keep scheduled outreach off for launch until separately validated. |
| Pro entitlement | Test-mode payment lifecycle, signed webhook/order checks, and isolation between test and live credentials. | Validate account-specific sandbox activation; do not switch on live charges during Agent Mode QA. |

Record a deployed check only after running it against the actual release and
documenting the result. For OAuth and billing rollout requirements, see
[Agent Mode launch gates](AGENT_LAUNCH_CHECKLIST.md).


Company discovery uses the public Greenhouse and Lever posting APIs for the
employer boards declared in `company_discovery.py`. It no longer depends on
Google Programmable Search credentials. Results are source-linked, not an
exhaustive search of the Indian job market. Some cities may return no matching
listings on these boards.
