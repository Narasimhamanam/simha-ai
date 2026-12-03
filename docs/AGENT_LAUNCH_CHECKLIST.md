# Simha Agent Mode launch gates

Start with a small owner-approved pilot on the production domain. Do not market
Google integrations or turn on real charges until the corresponding gates pass.

## Connect and control Google accounts

- Configure a production Google OAuth web client and its matching secret on Render;
  use staging credentials only for staging. Keep secrets out of Git and chat.
- Register the exact Gmail and Calendar callback URLs in that client and set the
  matching Render callback settings. Keep `SECRET_KEY` stable once tokens exist.
- Verify Gmail sending permission and Calendar event permission independently.
  Connect, cancel, reload, disconnect, and reconnect. Confirm refresh tokens are
  stored encrypted. Use a dedicated QA Google account for permission grants.
- Once explicitly approved, send one message to a controlled test mailbox and
  create one private calendar event without guests. Verify only approved recipients
  and reviewed events can trigger external actions.
- Prepare Google OAuth production verification and the consent screen, with clear
  privacy and retention information. Do not publish an unverified connection as
  generally available.

## Pro Agent workflows

- Test empty and populated states; upload and delete a sample résumé.
- Verify manual campaign creation, draft generation, edit, approval and reapproval,
  verified recipients, suppression, and queue review. Keep drafts useful even when
  Google connections are not available.
- Keep scheduled email off until delivery safety, duplicate prevention, quotas,
  and the existing queue have been verified. Do not enable it as part of checkout.

## Billing launch

- Confirm sandbox capture in the test dashboard and Pro activation, as distinct
  from a real sale. Verify test access is not recognized in live mode.
- Before changing modes, verify production credentials, signed Razorpay webhook
  delivery, display of terms and refund policy, and production FAQ/support.
- Require explicit approval before enabling real charges. Keep a documented
  switch-off path. Test the production flow with one approved transaction before
  a broader launch.
