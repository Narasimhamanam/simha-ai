import { useState } from "react";
import { parseInterviewInvite } from "../services/interviewInvite";

export default function AgentInterviewInvite({ disabled, onPrefill }) {
  const [invite, setInvite] = useState("");
  const [status, setStatus] = useState("");
  function prefill() {
    const timing = parseInterviewInvite(invite);
    if (!timing) {
      setStatus("I need one unambiguous date, time range, and time zone. Enter them manually below or follow the example.");
      return;
    }
    onPrefill(timing);
    setStatus("Times copied to the draft below. Verify the date and time zone, then review. No event was created and no guests were added.");
  }
  return (
    <details className="rounded border border-[var(--border)] p-2 space-y-2 text-sm">
      <summary className="cursor-pointer font-semibold">Paste interview timing</summary>
      <label className="block">Interview timing, for example 7 Jan 2027, 2:30 PM to 3:15 PM IST
        <textarea rows={2} maxLength={6000} className="mt-1 w-full rounded border border-[var(--border)] bg-transparent p-2"
          value={invite} onChange={(event) => { setInvite(event.target.value); setStatus(""); }} />
      </label>
      <button type="button" disabled={disabled || !invite.trim()} onClick={prefill} className="btn-ghost">Copy times to event draft</button>
      {status && <p role="status">{status}</p>}
    </details>
  );
}
