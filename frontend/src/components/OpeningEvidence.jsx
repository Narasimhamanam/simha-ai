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
  const emailSource = publicLink(contact?.source || contact?.sourceUrl || opening.provenanceUrl || opening.url);
  const listingSource = publicLink(opening.provenanceUrl || opening.url);
  const compensation = stringValue(opening.compensation);
  const compensationSource = compensation ? publicLink(opening.compensationSource) : null;
  const matches = Array.isArray(opening.skillsMatches) ? [...new Set(opening.skillsMatches.map(stringValue).filter(Boolean))] : [];
  return (
    <div className="space-y-2 break-words">
      <p className="text-[var(--muted)]">{opening.snippet}</p>
      <dl className="space-y-1 text-xs">
        <div><dt className="inline font-semibold">Location: </dt><dd className="inline">{opening.location || "Not published"}</dd></div>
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
        {opening.trackerUrl ? (
          <div><dt className="inline font-semibold">Source: </dt><dd className="inline">Tracker lead. Check whether it is still open on the employer’s site.</dd></div>
        ) : (
          <div><dt className="inline font-semibold">Source: </dt><dd className="inline">
            {listingSource ? <a href={listingSource} target="_blank" rel="noreferrer" className="underline">Employer listing</a> : "Not available"}
          </dd></div>
        )}
      </dl>
    </div>
  );
}
