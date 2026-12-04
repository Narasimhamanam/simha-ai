import { useState } from "react";
const stringValue = (value) => typeof value === "string" ? value.trim() : "";

function publicLink(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
  } catch {
    return null;
  }
}

export default function OpeningEvidence({ opening, email = false }) {
  const [expanded, setExpanded] = useState(false);
  const contact = email ? opening.contacts?.[0] : null;
  const emailSource = publicLink(opening.contactEvidence?.sourceUrl || opening.email_source || contact?.source || contact?.sourceUrl);
  const listingSource = publicLink(opening.source_url || opening.provenanceUrl || opening.apply_url || opening.url);
  const compensation = stringValue(opening.pay || opening.compensation);
  const compensationSource = compensation ? publicLink(opening.compensation_source || opening.pay_source || opening.compensationSource) : null;
  const publishedMatches = opening.matched_skills || opening.skillsMatches;
  const matches = Array.isArray(publishedMatches) ? [...new Set(publishedMatches.map(stringValue).filter(Boolean))] : [];
  const score = opening.match_score;
  const hasScore = Number.isInteger(score) && score >= 0 && score <= 100;
  const workMode = (stringValue(opening.work_mode) || stringValue(opening.workMode)).replaceAll("_", " ");
  const sourceLabel = stringValue(opening.source_type || opening.source).replaceAll("_", " ");
  const checked = opening.listingCheckedAt ? new Date(opening.listingCheckedAt) : null;
  const deadline = /^\d{4}-\d{2}-\d{2}$/.test(opening.application_deadline || "") ? opening.application_deadline : "";
  const duration = opening.internship_duration;
  const requirements = Array.isArray(opening.eligibility_requirements)
    ? opening.eligibility_requirements.filter((row) => stringValue(row?.evidence)).slice(0, 6)
    : [];
  const leads = !email && Array.isArray(opening.provider_leads)
    ? opening.provider_leads.filter((lead) => lead?.permission === "not_authorized" && stringValue(lead.email))
    : [];
  return (
    <div className="space-y-2 break-words">
      <p>{[opening.location, compensation].filter(Boolean).join(" · ")}</p>
      <button type="button" className="btn-ghost" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>Details</button>
      {expanded && <>
      <p className="text-[var(--muted)]">{opening.snippet}</p>
      <dl className="space-y-1 text-xs">
        <div><dt className="inline font-semibold">Location: </dt><dd className="inline">{opening.location || "Not published"}</dd></div>
        <div><dt className="inline font-semibold">Work mode: </dt><dd className="inline capitalize">{workMode || "Not published"}</dd></div>
        <div><dt className="inline font-semibold">Résumé match: </dt><dd className="inline">{hasScore ? `${score}/100 (estimate based on published skills)` : "Not enough published skills"}</dd></div>
        {stringValue(contact?.name) && (
          <div><dt className="inline font-semibold">Published contact: </dt><dd className="inline">{contact.name}</dd></div>
        )}
        {contact && (
          <div>
            <dt className="inline font-semibold">Published application email: </dt>
            <dd className="inline">
              {contact.email}
              {emailSource && <> · <a href={emailSource} target="_blank" rel="noreferrer" className="underline">Email source</a></>}
            </dd>
          </div>
        )}
        <div>
          <dt className="inline font-semibold">Compensation: </dt>
          <dd className="inline">
            {compensation || "Not published"}
            {compensationSource && <> · <a href={compensationSource} target="_blank" rel="noreferrer" className="underline">Compensation source</a></>}
          </dd>
        </div>
        {deadline && <div>
          <dt className="inline font-semibold">Published application deadline: </dt><dd className="inline">{deadline}</dd>
        </div>}
        {Number.isFinite(duration?.value) && stringValue(duration?.unit) && <div>
          <dt className="inline font-semibold">Published duration: </dt><dd className="inline">{duration.value} {duration.unit}</dd>
        </div>}
        {matches.length > 0 && (
          <div><dt className="inline font-semibold">Skills matching your résumé: </dt><dd className="inline">{matches.join(", ")}</dd></div>
        )}
        {checked && !Number.isNaN(checked.valueOf()) && (
          <div><dt className="inline font-semibold">Employer source checked: </dt><dd className="inline">{checked.toLocaleString()}</dd></div>
        )}
        {opening.trackerUrl || opening.tracker_url ? (
          <div><dt className="inline font-semibold">Source: </dt><dd className="inline">Tracker lead. Check whether it is still open on the employer’s site.</dd></div>
        ) : (
          <div><dt className="inline font-semibold">Source: </dt><dd className="inline">
            {listingSource ? <a href={listingSource} target="_blank" rel="noreferrer" className="underline">{sourceLabel || "Employer listing"}</a> : "Not available"}
          </dd></div>
        )}
      </dl>
      {requirements.length > 0 && (
        <details className="text-xs">
          <summary className="cursor-pointer font-semibold">Published eligibility requirements</summary>
          <ul className="mt-1 list-disc pl-4">{requirements.map((item, index) => <li key={index}>{item.evidence}</li>)}</ul>
        </details>
      )}
      {Array.isArray(opening.riskFlags) && opening.riskFlags.length > 0 && (
        <div className="rounded border border-amber-500/40 p-2 text-xs">
          <p className="font-semibold">Check before sharing personal information</p>
          <ul className="list-disc pl-4">{opening.riskFlags.map((flag, index) => (
            <li key={index}>{typeof flag === "string" ? flag : flag.label || flag.message || "Review this entry on the employer source."}</li>
          ))}</ul>
        </div>
      )}
      {leads.length > 0 && (
        <details className="text-xs">
          <summary className="cursor-pointer">Unverified contact leads (not for sending)</summary>
          <p className="mt-1">These provider leads are not published application addresses. They cannot be selected or used to send through Simha.</p>
          <ul className="mt-1 space-y-1">
            {leads.map((lead) => {
              const source = publicLink(lead.source_url);
              const sourceName = stringValue(lead.source) || "Contact provider";
              return <li key={`${lead.email}:${sourceName}`}>
                {lead.email} · {source ? <a href={source} target="_blank" rel="noreferrer" className="underline">{sourceName}</a> : sourceName}
              </li>;
            })}
          </ul>
        </details>
      )}
      </>}
    </div>
  );
}
