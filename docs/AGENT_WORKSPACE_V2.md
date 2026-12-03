# Agent Workspace update

This change keeps React/Vite on Vercel, FastAPI on Render, Firebase sign-in, and MongoDB. Nothing in this feature changes payments or enables automatic sending on its own.

## Google Workspace

Use **Settings → Connections**, or the connection card in Agent Mode. The default consent asks for OpenID identity and the narrow Gmail send and Calendar events scopes. Gmail and Calendar share an encrypted user-bound grant and access tokens refresh in the background where possible. Separately connected legacy users can keep those connections working until they choose to combine them. A new restricted Gmail read scope is not required. Custom redirect deployments may set GOOGLE_OAUTH_REDIRECT_URI; otherwise the existing registered Gmail callback is reused. Register any new redirect URI exactly before switching it. Test with one approved account in staging before shipping; Google's live consent and published-app verification remain external launch gates.

**Disconnect** removes local access and attempts Google's revocation. If Google cannot be reached, the UI distinguishes that from a confirmed upstream revoke. Sign-in and the Simha account itself are not deleted.

## Job research and email evidence

Openings include employer, domain if known, role, location, published work mode and compensation, official application URL, and explicit skill overlap. The percentage is a heuristic based on published listing skills and the user's résumé, not a probability of getting hired. If listing evidence is missing, the score remains unknown. Résumé research stays local; only the separately requested drafting operation can send its contact-redacted excerpt to the existing AI provider.

A direct email requires employer-published application instructions for that opening (or expressly for current openings), valid syntax and mail-domain DNS. An MX record does not prove a mailbox accepts mail or that an employer wants an application. Employer-page checks are on known domains and bounded; tracker-only sources remain portal-only. Optional third-party provider results, when enabled and configured, are separate research leads. They are neither employer authorization nor permission to send. The server operator must enable AGENT_CONTACT_PROVIDER_LEADS_ENABLED and configure a provider key; each search also requires opting in. Do not enable a quota-consuming integration without operator approval.

## Modes and limits

- **Draft Only:** Generate role-specific drafts, then choose whether to explicitly approve a reviewed batch.
- **Auto-send after approval:** Review and approve the exact eligible recipients, messages, sender and stored résumé PDF. The server requires a published direct-email route and a known match score at or above the campaign threshold. It does not send on Discover, draft creation, choosing the toggle, or a timer. Once approved, the existing worker paces eligible approved deliveries approximately 2–5 minutes apart and records status. Use the campaign status or queue to see which items remain. Previously unselected or below-threshold roles are never silently added.
- The configurable daily limit defaults to 20 per user. A separate rolling hourly cap limits attempts. Confirmed rejections do not consume the daily delivery allowance; uncertain outcomes do. Matching recipients and employer-role pairs are deduplicated per owner in discovered outreach. Uncertain Gmail outcomes are not retried automatically; check Sent before resolving.
- On the free Render service the worker may sleep or restart. Approval has a bounded dispatch window. The worker rechecks sender, résumé, opt-outs and employer evidence before each send. Pausing the existing delivery flag stops dispatch; it never falls back to an unreviewed send.

## QA

Run the backend and frontend suites with test fixtures; provider tests mock all credentials and outbound sends. Before turning on new behavior in production, use an approved staging Gmail account, a synthetic résumé, and one explicitly approved destination you own. Never send a test to an employer. Review exactly one draft and attachment before testing; then confirm the queue result and the message in Sent.
