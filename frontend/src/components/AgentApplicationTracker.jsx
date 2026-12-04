import { useCallback, useEffect, useState } from "react";
import API from "../services/api";

const BASE = "/api/agent/tracker";
const STAGES = {
  shortlisted: "Shortlisted",
  applied: "Applied",
  replied: "Replied",
  interviewed: "Interviewed",
  rejected: "Rejected",
  offered: "Offer received",
};
const STATUS = {
  accepted_by_gmail: "Accepted by Gmail",
  reported_applied_on_portal: "Portal application marked by you",
  not_verified_by_simha: "Manually tracked",
  queued: "Queued",
  sending: "Sending",
  failed: "Failed",
  needs_review: "Needs review",
  cancelled: "Cancelled",
  unknown: "Unknown",
};

const EMPTY = { company: "", title: "", url: "" };

function formatDate(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? "" : new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(date);
}

function formatTime(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? "" :
    new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
}

function localInputValue(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return "";
  return new Date(date.valueOf() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

function reminderDue(row, now) {
  return row.followUpReminderAt && new Date(row.followUpReminderAt).valueOf() <= now;
}

function FollowUpTools({ row, now, pending, onSave }) {
  if (!row.canSetFollowUp) return null;
  const message = `Subject: Following up on my application for ${row.title}

Hello,

I’m following up on my application for the ${row.title} role at ${row.company}. I’m still interested in the opportunity and would appreciate any updates you can share about the hiring process.

Thank you for your time.`;
  return (
    <section className="space-y-2 border-t border-[var(--border)] pt-2" aria-label="Follow-up tools">
      {row.followUpReminderAt
        ? <p className="text-sm"><strong>{reminderDue(row, now) ? "Reminder due" : "Reminder set"}</strong> · {formatTime(row.followUpReminderAt)}</p>
        : row.suggestedFollowUpAt && <p className="text-sm">{row.followUpDue ? "Follow-up suggested now" :
            `Consider following up after ${formatDate(row.suggestedFollowUpAt)}`}.</p>}
      <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
        event.preventDefault();
        const input = new FormData(event.currentTarget).get("followUpDate");
        const date = new Date(input);
        if (!Number.isNaN(date.valueOf())) onSave(row.id, date.toISOString());
      }}>
        <label className="space-y-1 text-sm">Follow-up date (local time)
          <input key={row.followUpReminderAt || "empty"} className="input block" name="followUpDate" type="datetime-local"
            aria-label={`Follow-up date for ${row.title} at ${row.company}`}
            defaultValue={localInputValue(row.followUpReminderAt)} disabled={!!pending} required />
        </label>
        <button className="btn-ghost" type="submit" disabled={!!pending}>Save in-app reminder</button>
        {row.followUpReminderAt && <button className="btn-ghost" type="button" disabled={!!pending}
          onClick={() => onSave(row.id, null)}>Clear reminder</button>}
      </form>
      <p className="text-xs text-[var(--muted)]">Reminders appear only in this tracker. Simha does not send notifications or emails.</p>
      <details className="text-sm">
        <summary className="cursor-pointer">Draft a follow-up to copy</summary>
        <p className="py-1">Review and edit this starter message before sending it yourself.</p>
        <textarea aria-label="Copyable follow-up draft" className="input w-full" rows={6} readOnly value={message} />
      </details>
    </section>
  );
}

function textError(error, fallback) {
  const detail = error?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}

function downloadCsv(content, name) {
  const url = URL.createObjectURL(new Blob([content], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function AgentApplicationTracker({ campaigns = [], onReviewCampaign }) {
  const [report, setReport] = useState(null);
  const [pending, setPending] = useState("");
  const [form, setForm] = useState(EMPTY);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [limit, setLimit] = useState(12);
  const [filter, setFilter] = useState("all");
  const [now, setNow] = useState(() => Date.now());

  const load = useCallback(async (signal) => {
    try {
      const { data } = await API.get(BASE, { signal, skipRetry: true });
      if (!signal?.aborted) setReport(data);
    } catch (err) {
      if (!signal?.aborted) setError(textError(err, "Could not load the tracker. Try refreshing."));
    }
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    void Promise.resolve().then(() => {
      if (!controller.signal.aborted) return load(controller.signal);
    });
    return () => controller.abort();
  }, [load]);

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(timer);
  }, []);

  async function operate(action, handler, fallback) {
    if (pending) return;
    setPending(action);
    setError("");
    setNotice("");
    try {
      await handler();
    } catch (err) {
      setError(textError(err, fallback));
    } finally {
      setPending("");
    }
  }

  function updateRow(data) {
    setReport((old) => old && ({ ...old, applications: old.applications.map((app) => app.id === data.id ? data : app) }));
  }

  function saveFollowUp(id, dueAt) {
    return operate("follow-up", async () => {
      const { data } = await API.put(`${BASE}/${encodeURIComponent(id)}/follow-up`, { dueAt }, { skipRetry: true });
      updateRow(data);
      setNotice(dueAt ? "In-app reminder saved." : "In-app reminder cleared.");
    }, "Could not change this reminder.");
  }

  function campaignName(id) {
    const existing = campaigns.find((campaign) => (campaign._id ?? campaign.id) === id);
    return existing?.role || "Saved campaign";
  }

  const visibleRows = (report?.applications || []).filter((row) =>
    filter === "all" || row.deliveryStatus === filter || row.manualStage === filter ||
    (filter === "needs_review" && row.deliveryStatus === "needs_review") ||
    (filter === "follow_up_due" && reminderDue(row, now)));
  const reminderCount = (report?.applications || []).filter((row) => reminderDue(row, now)).length;
  const visibleInbox = (report?.approvalInbox || []).filter((row) =>
    !campaigns.length || campaigns.some((campaign) => (campaign._id ?? campaign.id) === row.campaignId));

  return (
    <section aria-label="Application tracker" className="space-y-4 rounded-2xl border border-[var(--border)] p-4">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-lg font-semibold">Application tracker</h3>
        <div className="flex flex-wrap gap-2">
          <button type="button" className="btn-ghost" disabled={!!pending}
            onClick={() => operate("refresh", () => load(), "Could not refresh the tracker.")}>Refresh tracker</button>
          <button type="button" className="btn-ghost" disabled={!!pending || !report?.applications.length}
            onClick={() => operate("export", async () => {
              const { data } = await API.get(`${BASE}/export.csv`, { responseType: "text", skipRetry: true });
              downloadCsv(data, "simha-applications.csv");
            }, "Could not export your applications.")}>Export applications CSV</button>
        </div>
      </header>
      {error && <p role="alert" className="text-sm">{error}</p>}
      {notice && <p role="status" className="text-sm">{notice}</p>}
      {!report && !error && <p role="status" className="text-sm">Loading tracker…</p>}
      {report && <>
        <section aria-label="Approval inbox" className="space-y-2 rounded-xl border border-[var(--border)] p-3">
          <h4 className="font-semibold">Approval inbox</h4>
          <p className="text-xs text-[var(--muted)]">Prepared drafts are not queued. Open a campaign to select emails and review the exact attachments and recipients before approval.</p>
          {visibleInbox.length === 0 && <p className="text-sm">No prepared drafts in your approval inbox.</p>}
          {report.approvalInboxTruncated && <p className="text-xs">Showing the most recent prepared drafts.</p>}
          <ul className="space-y-2">
            {visibleInbox.map((row) => (
              <li key={row.campaignId} className="flex flex-wrap items-center justify-between gap-2 text-sm">
                <span>{campaignName(row.campaignId)} · {row.preparedDraftCount} prepared</span>
                {onReviewCampaign && <button type="button" className="btn-ghost"
                  onClick={() => onReviewCampaign(row.campaignId)}>Review campaign drafts</button>}
              </li>
            ))}
          </ul>
        </section>
        <p className="text-sm">
          Last {report.summary.periodDays} days: <strong>{report.summary.gmailAcceptedInPeriod}</strong> accepted by Gmail,{" "}
          <strong>{report.summary.portalReportedInPeriod}</strong> portal applications you marked,{" "}
          <strong>{report.summary.manuallyMarkedAppliedInPeriod}</strong> manually logged.
          Gmail acceptance does not confirm delivery to the employer.
        </p>
        {reminderCount > 0 && <button type="button" className="btn-ghost" onClick={() => {
          setLimit(12);
          setFilter("follow_up_due");
        }}>View {reminderCount} due {reminderCount === 1 ? "reminder" : "reminders"}</button>}
        {report.applicationsTruncated && <p className="text-xs">This view and export include recent records only; the counts reflect this view.</p>}
      </>}
      <form className="space-y-2 rounded-xl border border-[var(--border)] p-3" onSubmit={(e) => {
        e.preventDefault();
        void operate("add", async () => {
          await API.post(BASE, form, { skipRetry: true });
          setForm(EMPTY);
          setNotice("Application added to your shortlist. Nothing was sent.");
          await load();
        }, "Could not add this application.");
      }}>
        <h4 className="font-semibold">Add an opening to your shortlist</h4>
        <div className="grid gap-2 sm:grid-cols-2">
          <label className="text-sm">Company<input className="input w-full" required maxLength={160} value={form.company}
            onChange={(e) => setForm({ ...form, company: e.target.value })} /></label>
          <label className="text-sm">Role<input className="input w-full" required maxLength={250} value={form.title}
            onChange={(e) => setForm({ ...form, title: e.target.value })} /></label>
          <label className="text-sm sm:col-span-2">Listing link (optional)<input className="input w-full" type="url"
            maxLength={2048} value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} /></label>
        </div>
        <button type="submit" className="btn-primary" disabled={!!pending}>Add to shortlist</button>
      </form>
      {report && (
        <label className="text-sm">Filter tracked applications{" "}
          <select className="input" value={filter} onChange={(event) => {
            setFilter(event.target.value);
            setLimit(12);
          }}>
            <option value="all">All stages</option>
            <option value="queued">Queued</option>
            <option value="accepted_by_gmail">Accepted by Gmail</option>
            <option value="failed">Failed</option>
            <option value="reported_applied_on_portal">Website applications</option>
            <option value="needs_review">Needs review</option>
            <option value="follow_up_due">Follow-up reminders due</option>
            {Object.entries(STAGES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
      )}
      {report && visibleRows.length === 0 && <p className="text-sm">{filter === "all"
        ? "No tracked applications yet." : "No applications in this stage."}</p>}
      <ul className="space-y-2">
        {visibleRows.slice(0, limit).map((row) => (
          <li key={row.id} className="space-y-2 rounded-xl border border-[var(--border)] p-3">
            <h4 className="break-words font-semibold">{row.company} · {row.title}</h4>
            <p className="text-sm">{STATUS[row.deliveryStatus] || STATUS.unknown}
              {row.appliedAt && ` · ${formatDate(row.appliedAt)}`}</p>
            {row.url && <a href={row.url} target="_blank" rel="noopener noreferrer" className="text-sm underline">Open listing</a>}
            <div className="flex flex-wrap items-center gap-2">
              <label className="text-sm">Your tracking stage{" "}
                <select className="input" disabled={!!pending} value={row.manualStage || ""}
                  aria-label={`Tracking stage for ${row.title} at ${row.company}`} onChange={(event) => {
                    const stage = event.target.value;
                    if (!stage) return;
                    void operate("stage", async () => {
                      const { data } = await API.patch(`${BASE}/${encodeURIComponent(row.id)}`, { stage }, { skipRetry: true });
                      updateRow(data);
                      await load();
                    }, "Could not update your tracking stage.");
                  }}>
                  <option value="" disabled>Not reported</option>
                  {Object.entries(STAGES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select>
              </label>
              <button type="button" className="btn-ghost" disabled={!!pending} onClick={() => operate("proof", async () => {
                const { data } = await API.get(`${BASE}/${encodeURIComponent(row.id)}/proof.csv`, { responseType: "text", skipRetry: true });
                downloadCsv(data, "simha-application-proof.csv");
              }, "Could not download this application record.")}>Download record</button>
            </div>
            {!!row.stageHistory?.length && (
              <details className="text-sm">
                <summary className="cursor-pointer">Tracking history</summary>
                <ul className="mt-1 space-y-1">
                  {row.stageHistory.slice().reverse().map((change, index) => (
                    <li key={`${change.at}-${index}`}>{formatTime(change.at)} · You recorded{" "}
                      {change.from && `${STAGES[change.from] || "Unknown"} → `}{STAGES[change.to]}</li>
                  ))}
                </ul>
              </details>
            )}
            <FollowUpTools row={row} now={now} pending={pending} onSave={saveFollowUp} />
          </li>
        ))}
      </ul>
      {visibleRows.length > limit && <button type="button" className="btn-ghost"
        onClick={() => setLimit((current) => current + 12)}>Show more applications</button>}
    </section>
  );
}
