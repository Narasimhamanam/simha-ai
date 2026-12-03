# Simha AI deployment: Vercel + Render

| Environment | Vercel frontend | Render backend |
| --- | --- | --- |
| Production | `https://simha-ai.vercel.app` (`main`) | `https://simha-ai-backend.onrender.com` |
| Staging | Stable Vercel branch alias for `fix/login-pricing-staging` | `https://simha-agent-staging.onrender.com` |

Use the existing Vercel project connected to `Narasimhamanam/simha-ai`.
Set the Vercel Root Directory to `frontend`; its `vercel.json` serves
the SPA when visitors refresh direct links. Scope `VITE_SIMHA_API_ORIGIN` by
environment: production must reach the production API, and the staging
branch must use the staging API. The legacy `VITE_BACKEND_URL` remains a fallback. Keep the existing `VITE_FIREBASE_*`
browser configuration. Never put backend credentials in `VITE_*` variables.

For each new frontend origin:

1. Add the exact origin to the corresponding Render `ALLOWED_ORIGINS`
   without dropping working callers.
2. Add its hostname to Firebase Authentication authorized domains. In
   Google Cloud, register the exact Gmail and Calendar callback URLs
   (`/?oauth=gmail` and `/?oauth=calendar`). Keep current URLs until the
   new callbacks are working.
3. Coordinate changing the matching Render OAuth callback settings with
   the frontend cutover. These settings select one callback per provider;
   leaving an old domain online does not by itself preserve its OAuth flow.
4. Verify direct links (`/pricing`, `/agent`, `/payment/status`), static
   assets, API health and cross-origin access, sign-in, Agent Mode, and
   OAuth return. Test billing on staging only; this migration does not
   enable live payments or scheduled email.

Retain the old frontend deployments until verification succeeds. If
the switch fails, restore the previous callback settings and direct
users back to the old frontend. Disconnect Netlify only after confirming
it is no longer needed as a fallback or required GitHub check.
