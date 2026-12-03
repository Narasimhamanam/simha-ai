const activeStatuses = new Set(["approved", "running", "recovering", "paused"]);

export function isBatchInProgress(batch) {
  return activeStatuses.has(batch?.status);
}

export function canApprovePreview(batch, { gmailUsable, gmailEmail, attachmentVersion, uncertain, now = Date.now() }) {
  return Boolean(batch?.status === "previewed" && batch.id && batch.previewHash && batch.items?.length
    && gmailUsable && gmailEmail && gmailEmail === batch.senderEmail && attachmentVersion
    && attachmentVersion === batch.resumeVersion && !uncertain && parseAgentTimestamp(batch.expiresAt) > now);
}

export function mostRelevantBatch(response) {
  const batches = Array.isArray(response) ? response : response?.batches || [];
  return batches.find(isBatchInProgress) ?? batches[0] ?? null;
}

export function normalizeWebsiteApplications(response) {
  return Array.isArray(response) ? response : response?.applications || [];
}

export function listingTitle(listing) {
  return listing.listingTitle || listing.title || "";
}

export function listingKey(listing) {
  return listing.listingId || JSON.stringify([listing.url, listingTitle(listing)]);
}

export function findWebsiteApplication(applications, listing) {
  return applications.find((app) => app.url === listing.url
    && (!app.title || !listingTitle(listing) || app.title === listingTitle(listing)));
}

export function readTabValue(key) {
  try { return sessionStorage.getItem(key) || ""; } catch { return ""; }
}

export function writeTabValue(key, value) {
  try {
    if (value) sessionStorage.setItem(key, value);
    else sessionStorage.removeItem(key);
  } catch { /* Storage unavailable; app remains usable. */ }
}


export function parseAgentTimestamp(value) {
  if (typeof value !== "string") return NaN;
  return Date.parse(/(?:Z|[+-]\d{2}:\d{2})$/i.test(value) ? value : value + "Z");
}
