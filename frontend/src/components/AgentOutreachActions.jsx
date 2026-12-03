import AgentActionText from "./AgentActionText";

export default function AgentOutreachActions({
  headingRef, busy, selectionCount, readyCount, prepareProgress, previewPending, readiness, error,
  batchReview, onPrepare, onReview, onOpenReview, needsResumeAction, resumeActionLabel, onResume,
  onCheckDelivery, deliveryChecking, onSelectDrafts, readyChecks, campaignPaused,
}) {
  return (
    <section aria-labelledby="email-application-steps" className="space-y-2 rounded-xl border border-[var(--border)] bg-[var(--bg)] p-3">
      <h4 id="email-application-steps" ref={headingRef} tabIndex={-1} className="font-semibold">Send email applications</h4>
      <p className="text-xs">Select listings below, prepare drafts, then review and approve the exact emails. Only “Approve &amp; send” or “Approve &amp; queue” in the exact preview can send.</p>
      <p className="text-xs" role="status">{selectionCount} selected listings · {readyCount} drafts ready for review</p>
      {readyChecks?.length > 0 && (
        <details className="rounded-lg border border-[var(--border)] p-2 text-xs">
          <summary className="cursor-pointer font-semibold">Check application readiness</summary>
          <dl className="mt-2 space-y-1">
            {readyChecks.map(([label, detail]) => <div key={label}>
              <dt className="inline font-semibold">{label}: </dt><dd className="inline">{detail}</dd>
            </div>)}
          </dl>
        </details>
      )}
      {selectionCount > 0 && needsResumeAction && (
        <div className="space-y-1 rounded-lg border border-[var(--border)] p-2">
          <p className="text-sm">Simha needs the original résumé file before it can send applications. Your selections will stay checked.</p>
          <button type="button" className="btn-primary" disabled={busy} onClick={onResume}>{resumeActionLabel}</button>
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <button className={readyCount ? "btn-ghost" : "btn-primary"} type="button" disabled={busy || Boolean(readiness.prepareReasons.length)} onClick={onPrepare}
          aria-describedby="email-prepare-note" aria-busy={Boolean(prepareProgress)}>
          <AgentActionText active={Boolean(prepareProgress)}>
            {prepareProgress ? `Preparing drafts (${prepareProgress.finished}/${prepareProgress.total})…`
              : selectionCount ? `1. Prepare ${selectionCount} ${selectionCount === 1 ? "draft" : "drafts"}` : "1. Prepare drafts"}
          </AgentActionText>
        </button>
        {onSelectDrafts && <button type="button" className="btn-ghost" disabled={busy} onClick={onSelectDrafts}>Select prepared drafts</button>}
        {batchReview ? (
          <button className="btn-primary" type="button" disabled={busy} onClick={onOpenReview}>2. Open exact preview</button>
        ) : (
          <button className={readyCount ? "btn-primary" : "btn-ghost"} type="button"
            disabled={busy || campaignPaused || Boolean(readiness.previewReasons.length)} onClick={onReview} aria-describedby="email-review-note" aria-busy={previewPending}>
            <AgentActionText active={previewPending}>{previewPending ? "Preparing exact preview…" : readyCount
              ? `2. Review ${readyCount} ${readyCount === 1 ? "email" : "emails"}` : "2. Review prepared emails to send"}</AgentActionText>
          </button>
        )}
      </div>
      <p id="email-prepare-note" className="text-xs text-[var(--muted)]">{readiness.prepareReasons.join(" ") || "Preparing drafts won’t send email."}</p>
      <p id="email-review-note" className="text-xs text-[var(--muted)]">{readiness.previewReasons.join(" ") || "The exact preview shows who will receive each email, the message, and the attachment."}</p>
      {onCheckDelivery && (
        <button type="button" className="btn-ghost" disabled={busy} aria-busy={deliveryChecking} onClick={onCheckDelivery}>
          <AgentActionText active={deliveryChecking}>{deliveryChecking ? "Checking email delivery…" : "Check email delivery again"}</AgentActionText>
        </button>
      )}
      {readiness.deliveryNote && <p className="text-sm" role="status">{readiness.deliveryNote}</p>}
      {error && <p className="text-sm break-words" role="alert">{error}</p>}
    </section>
  );
}
