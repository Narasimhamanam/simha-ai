# Razorpay & Agent Mode Release Handoff

## Live Billing Status (Fail-Closed)

Live billing is **disabled by default** in this branch:

- Checkout and verification routes (`POST /api/payments/create-order`, `POST /api/payments/verify`) use `credentials()`, which strictly requires a `rzp_test_` key and rejects live (`rzp_live_*`) keys with HTTP `503`.
- A separate `live_credentials()` helper in `backend/routes/razorpay_billing.py` enforces fail-closed checks:
  1. `RAZORPAY_LIVE_MODE` must be explicitly `"true"`.
  2. `RAZORPAY_KEY_ID` must start with `rzp_live_`.
  3. `RAZORPAY_KEY_SECRET` and `RAZORPAY_WEBHOOK_SECRET` must both be non-empty.
- Do **not** switch checkout routes to `live_credentials()` or set `RAZORPAY_LIVE_MODE=true` until staging acceptance testing is signed off and production secrets are entered in Render.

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
