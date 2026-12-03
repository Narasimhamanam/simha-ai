# Agent Mode job research

This is a public-source research workflow inspired by the documented search-and-review pattern in [Gemini Spark](https://support.google.com/gemini/answer/17094507), not an integration with the closed Spark product. It uses the existing Simha stack and does not call Google Search Grounding or require a new service. [Grounding terms](https://ai.google.dev/gemini-api/terms#grounding-with-google-search) restrict programmatic collection of grounded links for crawling or building an index; those results are not a recruiting data feed.

1. Open or create a campaign, choose the role and up to five Indian cities, and optionally upload a résumé.
2. Discover searches configured ATS feeds, official employer careers pages, and read-only tracker leads. It uses only public sources. The uploaded résumé is read locally to match explicit skill keywords against available employer descriptions. Nothing from the résumé is sent to a search provider during discovery. Existing AI drafting is a separate, explicitly triggered flow.
3. Each role shows employer, location, the source and published salary/stipend when available. An employer-published hiring inbox qualifies for email only when the source explicitly invites applications; it is not a guarantee of a response. A general contact or support address, inferred email, or tracker result does not qualify. Pay displayed is evidence attached to the opening, never a market estimate or inferred from another role.
4. Email still requires review of the exact draft, attachment and sender, before the existing worker independently checks the employer evidence again. Site-only roles are listed separately; clicking does not apply automatically.
5. Campaign edits invalidate earlier search and review state. Delete confirmation hides the campaign without deleting the prior sent-history ledger; an active approved or sending batch prevents editing/deletion. Neither control schedules mail.

Public sources are bounded and not exhaustive. When an employer only accepts an application form, the role remains website-only. When no pay or named recruiter is published, the app does not guess.
