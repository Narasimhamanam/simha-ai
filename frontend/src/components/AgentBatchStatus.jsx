import { useEffect, useState } from "react";
import { canApprovePreview, isBatchInProgress, parseAgentTimestamp } from "../services/persistedAgentBatches";

const statusLabels = {
  approved: "Approved. Waiting to start.",
  running: "Sending only the emails you approved.",
  recovering: "Checking the status of interrupted deliveries.",
  paused: "Paused. Simha won’t start another email until you resume.",
  pausing: "Pause requested. An email already in progress may still finish.",
  completed: "Batch completed.",
  partial: "Batch partially completed. Check each email’s result below.",
  blocked: "Batch blocked. Check the results before creating another batch.",
  interrupted: "Batch interrupted. Check Sent mail before trying again.",
  cancelled: "Batch cancelled.",
};

const resultLabels = {
  sent: "Accepted by Gmail",
  pending: "Waiting",
  failed: "Failed",
  blocked: "Not sent",
  cancelled: "Cancelled before sending",
  deferred: "Not sent",
  uncertain: "Send unconfirmed",
  review: "Send unconfirmed",
};

function statusTime(timestamp) {
  const value = new Date(parseAgentTimestamp(timestamp));
  return Number.isNaN(value.valueOf()) ? "" : value.toLocaleString();
}

export default function AgentBatchStatus({
  batch, busy, gmailUsable, gmailEmail, attachmentVersion, uncertain, refreshError, capacityChanged, invalidPreview,
  onApprove, onRefresh, onCancel, onPause, onResume, onDownloadResume, deliveryAvailable,
  deliveryNote, actionError, headingRef,
}) {
  const [now, setNow] = useState(Date.now);
  const previewed = batch.status === "previewed";
  const paced = (batch.outreachMode || batch.outreach_mode) === "auto_send";
  const active = isBatchInProgress(batch);
  const stopping = Boolean(batch.stopRequestedAt);
  const nextSend = paced && active && batch.status !== "paused" && !stopping ? statusTime(batch.nextSendAt) : "";
  useEffect(() => {
    if (!previewed) return;
    const expires = parseAgentTimestamp(batch.expiresAt);
    const timer = setTimeout(() => setNow(Date.now()), Math.max(0, expires - Date.now() + 50) || 0);
    return () => clearTimeout(timer);
  }, [previewed, batch.expiresAt]);
  const expired = parseAgentTimestamp(batch.expiresAt) <= now;
  const detailsChanged = gmailEmail !== batch.senderEmail || attachmentVersion !== batch.resumeVersion;

  return (
    <section aria-label={previewed ? "Review exact batch" : "Batch status"} className="rounded-xl border border-[var(--border)] p-4 space-y-3">
      <h4 ref={headingRef} tabIndex={-1} className="font-semibold">{previewed ? "Review exact batch" : "Batch status"}</h4>
      {!previewed && <p role="status">{statusLabels[batch.status] || batch.status}</p>}
      {paced && <p className="text-sm">Auto-send after approval. Approved emails are paced roughly 2–5 minutes apart, subject to hourly and daily limits.</p>}
      {stopping && active && <p role="status">Stop requested. An email already in progress may still finish.</p>}
      {nextSend && <p className="text-sm">Next eligible send: {nextSend}</p>}
      {batch.message && <p className="text-xs">{batch.message}</p>}
      {uncertain && (
        <p className="text-sm" role="alert">Approval could not be confirmed. Check the saved status before taking another action. Do not approve this preview again.</p>
      )}
      {refreshError && <p className="text-sm" role="alert">{refreshError}</p>}
      {previewed && (
        <>
          <p className="text-sm font-medium">3. Approve only after reviewing the following emails. No email has been sent by opening this preview.</p>
          {!!deliveryNote && <p role="status" className="text-sm">{deliveryNote}</p>}
          {actionError && <p role="alert" className="text-sm">{actionError}</p>}
          {!batch.items.length && <p className="text-sm">No drafts can be sent in this preview. Wait for the sending limits to reset, then create a new preview.</p>}
          <p className="text-sm break-words">From: {batch.senderEmail || "No Gmail sender connected"}</p>
          <div className="flex flex-wrap items-center gap-2">
            <p className="text-sm break-words">Attachment on every email: <strong>{batch.resumeFileName}</strong></p>
            {onDownloadResume && <button type="button" className="btn-ghost" disabled={busy || expired || detailsChanged || invalidPreview}
              onClick={onDownloadResume}>Download exact attachment</button>}
          </div>
          <p className="text-xs text-[var(--muted)]">
            {batch.items.length} of {batch.selectedCount} selected drafts are eligible now{paced ? " under the match score and sending limits" : " under the sending limits"}.
            {batch.capacity && ` Remaining at preview: ${batch.capacity.hourlyRemaining} this hour, ${batch.capacity.dailyRemaining} today.`}
          </p>
          {batch.deferredCount > 0 && (
            <p className="text-sm">{batch.deferredCount} remain as drafts. They are not scheduled or sent later automatically.</p>
          )}
          {!!statusTime(batch.expiresAt) && <p className="text-xs">Preview expires: {statusTime(batch.expiresAt)}</p>}
          {expired && <p className="text-sm" role="status">This preview expired. Make a new preview to approve a batch.</p>}
          {detailsChanged && <p className="text-sm" role="status">Your Gmail sender or résumé changed. Make a new preview before sending.</p>}
          {capacityChanged && <p className="text-sm" role="status">Your available sending capacity changed. Make a new preview before sending.</p>}
          {invalidPreview && !capacityChanged && <p className="text-sm" role="status">The server no longer accepts this preview. Make a new preview before sending.</p>}
          {!gmailUsable && <p className="text-sm">Connect Gmail above before approving.</p>}
          {batch.items.map((draft) => (
            <article key={draft.draftId} className="rounded border border-[var(--border)] p-3 text-sm space-y-1 break-words">
              <p><strong>{draft.company}</strong> · To: {draft.recipient}</p>
              {draft.source && <a href={draft.source} target="_blank" rel="noreferrer" className="underline">Application email source</a>}
              <p>Subject: {draft.subject}</p>
              <p className="whitespace-pre-wrap break-words">{draft.body}</p>
            </article>
          ))}
        </>
      )}
      {!previewed && batch.results?.length > 0 && (
        <section aria-label="Batch results" className="space-y-1 text-sm">
          <h5 className="font-semibold">Batch results</h5>
          {batch.results.map((result) => (
            <p key={result.draftId} className="break-words">
              {result.company || batch.items?.find((item) => item.draftId === result.draftId)?.company || "Draft"}: {resultLabels[result.status] || result.status}
              {result.error ? ` · ${result.error}` : ""}
              {["uncertain", "review"].includes(result.status) ? " · Check Sent mail before retrying." : ""}
            </p>
          ))}
        </section>
      )}
      {Array.isArray(batch.audit) && batch.audit.length > 0 && <details className="rounded border border-[var(--border)] p-2 text-sm">
        <summary className="cursor-pointer font-semibold">Batch activity</summary>
        <ol className="mt-2 space-y-1">
          {batch.audit.slice(-16).map((entry, i) => <li key={i}>
            {statusTime(entry.at || entry.timestamp)} · {String(entry.event || entry.action || entry.type || "Batch updated").replaceAll("_", " ")}
          </li>)}
        </ol>
      </details>}
      <div className="flex flex-wrap gap-2">
        {previewed && (
          <button type="button" className="btn-primary" onClick={onApprove}
            disabled={busy || deliveryAvailable === false || capacityChanged || invalidPreview || Boolean(refreshError) || !canApprovePreview(batch, { gmailUsable, gmailEmail, attachmentVersion, uncertain, now })}>
            {paced ? "Approve & queue" : "Approve & send"} {batch.items.length} with résumé
          </button>
        )}
        {(uncertain || isBatchInProgress(batch) || refreshError) &&
          <button type="button" className="btn-ghost" disabled={busy} onClick={onRefresh}>Check batch status</button>}
        {previewed && onCancel &&
          <button type="button" className="btn-ghost" disabled={busy} onClick={onCancel}>Cancel preview</button>}
        {active && onCancel && !stopping &&
          <button type="button" className="btn-ghost" disabled={busy} onClick={onCancel}>Stop unsent emails</button>}
        {batch.status === "approved" && onPause && !stopping &&
          <button type="button" className="btn-ghost" disabled={busy} onClick={onPause}>Pause batch</button>}
        {batch.status === "paused" && onResume && !stopping &&
          <button type="button" className="btn-ghost" disabled={busy || deliveryAvailable === false} onClick={onResume}>Resume approved batch</button>}
      </div>
    </section>
  );
}
