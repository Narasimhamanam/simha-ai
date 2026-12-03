# Razorpay & Agent Mode Release Handoff

## Live Billing Status (Fail-Closed)

Live billing is **disabled by default** in this branch:

- Checkout and verification use test credentials by default. Setting `RAZORPAY_LIVE_MODE=true` selects the live credential validator.
- A separate `live_credentials()` helper in `backend/routes/razorpay_billing.py` enforces fail-closed checks:
  1. `RAZORPAY_LIVE_MODE` must be explicitly `"true"`.
  2. `RAZORPAY_KEY_ID` must start with `rzp_live_`.
  3. `RAZORPAY_KEY_SECRET` and `RAZORPAY_WEBHOOK_SECRET` must both be non-empty.
- Keep staging in Test Mode. Before enabling production billing, verify that the production frontend points to the production API and that its database is isolated from staging test entitlements.

## Production Render Variables (Enter Directly in Production Render)

Do not commit or share live values in chat, logs, or screenshots:

- `RAZORPAY_KEY_ID` (`rzp_live_...`)
- `RAZORPAY_KEY_SECRET`
- `RAZORPAY_WEBHOOK_SECRET`
- `RAZORPAY_LIVE_MODE` (`false` until approved for launch)

### Live Webhook URL

Configure this URL in Razorpay Live Mode Webhooks for `payment.captured`, `order.paid`, and `payment.failed`:

```
https://<your-production-backend>.onrender.com/api/webhooks/razorpay
```

## Agent Mode Environment Variables

- `SECRET_KEY` — 32+ byte random secret for Fernet/HKDF encryption of OAuth refresh tokens at rest.
- `GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_SECRET` — Google OAuth 2.0 client credentials.
- `GMAIL_OAUTH_REDIRECT_URI` — e.g. `https://<frontend-origin>/?oauth=gmail`
- `CALENDAR_OAUTH_REDIRECT_URI` — e.g. `https://<frontend-origin>/?oauth=calendar`
- `GOOGLE_SEARCH_API_KEY` / `GOOGLE_SEARCH_CX` — Google Programmable Search Engine for company discovery (optional; degrades gracefully when unset).
- `AGENT_MAX_SENDS_PER_HOUR` — defaults to `5`.

## Release verification

- Keep `RAZORPAY_TEST_CHECKOUT_ENABLED=false` (or unset) on production. For an owner-only rehearsal on the public site, set `RAZORPAY_TEST_ALLOWED_EMAILS` to the approved verified account(s), keep `RAZORPAY_LIVE_MODE=false`, and leave the broad test flag off. Clear the allowlist after the rehearsal. Use isolated staging for broader test access. The billing page now displays whether checkout is unavailable, test, or live.
- Agent Mode and usage quotas read captured Razorpay orders in the selected mode. Older Razorpay data copied into user profiles is not used to grant access. Legacy Cashfree pass behavior is unchanged.
- Use a dedicated, signed-in staging Pro account. Check that Agent Mode opens before and after Gmail or Calendar authorization, including after a reload. Do not send mail, create real calendar events, or initiate a real payment during a smoke check.
- Before operating live checkout, confirm the live Razorpay keys and webhook are configured, confirm webhooks reach the production API, and perform an owner-authorized end-to-end payment check. Never share keys or tokens in chat or commit them to the repo.
- The scheduled-email worker is disabled unless `AGENT_SCHEDULED_EMAIL_ENABLED=true`. Review the existing pending queue before enabling; deploying the release by itself must not start sending previously scheduled mail.
