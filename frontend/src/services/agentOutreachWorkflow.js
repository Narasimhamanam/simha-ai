export const WEBSITE_OPENINGS_PREVIEW = 5;

export function visibleWebsiteOpenings(openings, expanded) {
  return expanded ? openings : openings.slice(0, WEBSITE_OPENINGS_PREVIEW);
}

export function outreachReadiness({
  selectionCount, readyCount, preparedCount, hasResumeVersion, gmailUsable, senderEmail, needsPacedPdf,
  batchReview, batchInProgress, loadingBatchStatus, batchRefreshError, deliveryAvailable, deliveryReason, capacity,
}) {
  const prepareReasons = [];
  const previewReasons = [];
  if (batchReview) {
    prepareReasons.push("Finish or cancel the current preview first.");
    previewReasons.push("Your exact preview is ready below.");
  } else if (batchInProgress) {
    prepareReasons.push("Wait for the active approval to finish before preparing another batch.");
    previewReasons.push("An approved batch is already in progress.");
  } else {
    if (!selectionCount) prepareReasons.push("Select one or more listings with a published email address.");
    if (!hasResumeVersion) {
      const message = "Upload or replace your résumé to attach the original file.";
      prepareReasons.push(message);
      previewReasons.push(message);
    }
    if (needsPacedPdf) previewReasons.push("Upload a PDF résumé for auto-send after approval.");
    if (!gmailUsable) previewReasons.push("Connect Google with Gmail permission before reviewing for delivery. You can still prepare drafts.");
    else if (!senderEmail) previewReasons.push("Reconnect Google to confirm your Gmail sender address.");
    if (!readyCount) previewReasons.push(preparedCount
      ? "Select an eligible prepared draft below; auto-send also requires a published skills score at or above your campaign minimum."
      : "Prepare your selected listings first.");
    if (batchRefreshError) previewReasons.push(batchRefreshError);
    else if (loadingBatchStatus) previewReasons.push("Checking for an existing batch.");
  }
  const deliveryNote = deliveryAvailable === false
    ? (deliveryReason || "Batch delivery is paused. No applications will be sent.")
    : capacity?.remaining === 0
      ? "No email capacity is available right now. Your drafts will not be sent automatically later."
      : "";
  return { prepareReasons, previewReasons, deliveryNote };
}
