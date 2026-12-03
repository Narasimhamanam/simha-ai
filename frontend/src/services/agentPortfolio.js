// Stage a saved link as plain text in a draft, never in the send payload directly.
export function appendPortfolio(body, savedUrl, limit = 12000) {
  if (typeof savedUrl !== "string" || !savedUrl || /[\s\\]/.test(savedUrl)) {
    return { message: "Save a public HTTPS portfolio URL in Job searches first." };
  }
  let url;
  try {
    url = new URL(savedUrl);
  } catch {
    return { message: "Save a public HTTPS portfolio URL in Job searches first." };
  }
  if (url.protocol !== "https:" || !url.hostname.includes(".") || url.username || url.password || url.search) {
    return { message: "Save a public HTTPS portfolio URL in Job searches first." };
  }
  if (body.includes(savedUrl)) return { message: "This portfolio link is already in the draft." };
  const prefix = body.trimEnd();
  const text = `${prefix}${prefix ? "\n\n" : ""}Portfolio: ${savedUrl}`;
  return text.length <= limit
    ? { text, message: "Added to the editor only. Save your edits to keep it." }
    : { message: "Shorten the draft before adding your portfolio link." };
}
