const clean = (value, limit) => typeof value === "string" ? value.trim().slice(0, limit) : "";

export function makePortalAnswer({ company, role, evidence, interest }) {
  const safeCompany = clean(company, 160);
  const safeRole = clean(role, 200);
  const why = clean(interest, 1200);
  const experience = clean(evidence, 1800);
  if (!safeRole || !why || !experience) return "";
  return [
    `I am interested in the ${safeRole} role${safeCompany ? ` at ${safeCompany}` : ""}.`,
    why,
    experience,
  ].join("\n\n");
}
