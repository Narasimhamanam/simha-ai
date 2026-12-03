import { useState } from "react";
import { makePortalAnswer } from "../services/portalPrep";
import { listingTitle } from "../services/persistedAgentBatches";

export default function AgentPortalPrep({ opening }) {
  const [interest, setInterest] = useState("");
  const [evidence, setEvidence] = useState("");
  const [copied, setCopied] = useState("");
  const answer = makePortalAnswer({ company: opening.name, role: listingTitle(opening), evidence, interest });
  async function copy() {
    try {
      await navigator.clipboard.writeText(answer);
      setCopied("Copied. Check your answer again before pasting it into the employer form.");
    } catch {
      setCopied("Clipboard unavailable. Select and copy the text below.");
    }
  }
  return (
    <details className="rounded border border-[var(--border)] p-2 text-xs space-y-2">
      <summary className="cursor-pointer font-semibold">Prepare a portal answer</summary>
      <p>Build a draft for “Why are you interested and qualified?” from your own details. Simha does not fill, submit, or attest to anything on the employer’s site.</p>
      <label className="block">Why you want this role
        <textarea className="mt-1 w-full rounded border border-[var(--border)] bg-transparent p-2" rows={2} maxLength={1200} value={interest}
          onChange={(event) => { setInterest(event.target.value); setCopied(""); }} />
      </label>
      <label className="block">A real project, course, or result you can explain
        <textarea className="mt-1 w-full rounded border border-[var(--border)] bg-transparent p-2" rows={2} maxLength={1800} value={evidence}
          onChange={(event) => { setEvidence(event.target.value); setCopied(""); }} />
      </label>
      {answer && <><label className="block">Draft for your review
        <textarea className="mt-1 w-full rounded border border-[var(--border)] bg-transparent p-2" readOnly rows={5} value={answer} />
      </label><button type="button" className="btn-ghost" onClick={copy}>Copy answer</button></>}
      {copied && <p role="status">{copied}</p>}
    </details>
  );
}
