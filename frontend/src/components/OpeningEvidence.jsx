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
  const contact = email ? opening.contacts?.[0] : null;
  const emailSource = publicLink(opening.email_source || contact?.source || contact?.sourceUrl || opening.provenanceUrl || opening.url);
  const listingSource = publicLink(opening.source_url || opening.provenanceUrl || opening.apply_url || opening.url);
  const compensation = stringValue(opening.pay || opening.compensation);
  const compensationSource = compensation ? publicLink(opening.compensation_source || opening.pay_source || opening.compensationSource) : null;
  const publishedMatches = opening.matched_skills || opening.skillsMatches;
  const matches = Array.isArray(publishedMatches) ? [...new Set(publishedMatches.map(stringValue).filter(Boolean))] : [];
  const score = opening.match_score;
  const hasScore = Number.isInteger(score) && score >= 0 && score <= 100;
  const workMode = (stringValue(opening.work_mode) || stringValue(opening.workMode)).replaceAll("_", " ");
  const sourceLabel = stringValue(opening.source_type || opening.source).replaceAll("_", " ");
  const leads = !email && Array.isArray(opening.provider_leads)
    ? opening.provider_leads.filter((lead) => lead?.permission === "not_authorized" && stringValue(lead.email))
    : [];
  return (
    <div className="space-y-2 break-words">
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
        {matches.length > 0 && (
          <div><dt className="inline font-semibold">Skills matching your résumé: </dt><dd className="inline">{matches.join(", ")}</dd></div>
        )}
        {opening.trackerUrl || opening.tracker_url ? (
          <div><dt className="inline font-semibold">Source: </dt><dd className="inline">Tracker lead. Check whether it is still open on the employer’s site.</dd></div>
        ) : (
          <div><dt className="inline font-semibold">Source: </dt><dd className="inline">
            {listingSource ? <a href={listingSource} target="_blank" rel="noreferrer" className="underline">{sourceLabel || "Employer listing"}</a> : "Not available"}
          </dd></div>
        )}
      </dl>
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
    </div>
  );
}
