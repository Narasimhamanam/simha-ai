export const MAX_EMAIL_BATCH = 20;
export const DRAFT_PREPARE_CONCURRENCY = 3;

export function toggleBatchSelection(items, key) {
  return items.includes(key) ? items.filter((item) => item !== key)
    : items.length < MAX_EMAIL_BATCH ? [...items, key] : items;
}

export function splitDiscoveryResults(companies) {
  const email = [];
  const website = [];
  for (const company of companies ?? []) {
    if (company.outreach_channel !== "portal_only" && company.contacts?.[0]?.email && !company.trackerUrl && !company.tracker_url) email.push(company);
    else website.push(company);
  }
  return { email, website };
}

export async function prepareBatch(items, prepare, onProgress) {
  const responses = new Array(items.length);
  let nextIndex = 0;
  let finished = 0;
  async function worker() {
    while (nextIndex < items.length) {
      const index = nextIndex++;
      try {
        responses[index] = { status: "fulfilled", value: await prepare(items[index]) };
      } catch (reason) {
        responses[index] = { status: "rejected", reason };
      }
      onProgress?.(++finished, items.length);
    }
  }
  await Promise.all(Array.from({ length: Math.min(items.length, DRAFT_PREPARE_CONCURRENCY) }, worker));
  return responses;
}

export function isDraftEligibleForBatch(draft, campaign) {
  if (campaign?.outreach_mode !== "auto_send") return true;
  return draft.outreachChannel === "direct_email" && Number.isInteger(draft.matchScore)
    && draft.matchScore >= (campaign.min_match_score ?? 50) && draft.matchScore <= 100;
}
