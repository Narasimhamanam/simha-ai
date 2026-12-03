# Render frontend routing
The Simha production frontend is a Render static site that publishes `frontend/dist`. A direct visit or reload at a route such as `/pricing` or `/agent` needs to serve the Vite entry point. The checked-in `netlify.toml` does not configure Render.

In the existing frontend service's **Redirects/Rewrites** tab, add a **Rewrite** (not a Redirect) with Source `/*` and Destination `/index.html`. Render serves existing assets before applying the rule. Do not add this rule to the backend. See [Render's static site routing documentation](https://render.com/docs/redirects-rewrites).

After deployment, open `/pricing` directly while signed out, sign in from that page, and confirm billing loads without initiating checkout. Reload `/agent` while signed in, and test Gmail/Calendar callback success and cancellation in staging. A legacy `/payment/status?link_id=...` on a signed-out browser should prompt for sign-in and retain its query. Confirm that `/robots.txt` and a built JavaScript asset are still served as files.
