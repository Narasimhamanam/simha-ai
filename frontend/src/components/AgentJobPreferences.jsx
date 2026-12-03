import { useCallback, useEffect, useRef, useState } from "react";
import API from "../services/api";
import CityMultiSelect from "./CityMultiSelect";

const BASE = "/api/agent/job-preferences";
const MODES = { remote: "Remote", hybrid: "Hybrid", on_site: "On-site" };
const BLANK_FILTERS = { goal: "Any", role: "", locations: [], workModes: [], stipend: "Any", freshersOnly: false, internshipDurationMonths: null };
const BLANK_PROFILE = { graduationYear: null, experienceYears: null, authorizedInIndia: null, portfolioUrl: "", preferences: BLANK_FILTERS };
const FIELD = "w-full rounded border border-[var(--border)] bg-transparent p-2 text-sm";
const BUTTON = "btn-ghost";
const isPresent = (x) => x !== "" && x !== null && x !== undefined;

function inputError(error, fallback) {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const message = detail.find((row) => typeof row?.msg === "string")?.msg;
    return message ? message.replace(/^Value error, /, "") : fallback;
  }
  return fallback;
}

function Filters({ value, onChange }) {
  const set = (field, next) => onChange({ ...value, [field]: next });
  return (
    <div className="grid gap-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <label>Type<select className={FIELD} value={value.goal} onChange={(event) => {
          const goal = event.target.value;
          onChange({ ...value, goal, internshipDurationMonths: goal === "Internship" ? value.internshipDurationMonths : null });
        }}>
          <option>Any</option><option>Internship</option><option>Job</option>
        </select></label>
        <label>Role words<input className={FIELD} value={value.role} maxLength={120} placeholder="e.g. software engineer"
          onChange={(event) => set("role", event.target.value)} /></label>
      </div>
      <CityMultiSelect value={value.locations} onChange={(cities) => set("locations", cities)} />
      <p className="text-xs text-[var(--muted)]">Leave cities unselected for all locations in your saved results. Remote listings can match any selected city.</p>
      <fieldset>
        <legend>Work mode</legend>
        <div className="flex flex-wrap gap-3">
          {Object.entries(MODES).map(([mode, label]) => (
            <label className="flex items-center gap-1 text-sm" key={mode}>
              <input type="checkbox" checked={value.workModes.includes(mode)} onChange={(event) => set("workModes",
                event.target.checked ? [...value.workModes, mode] : value.workModes.filter((item) => item !== mode))} />
              {label}
            </label>
          ))}
        </div>
      </fieldset>
      <div className="grid gap-2 sm:grid-cols-2">
        <label>Compensation<select className={FIELD} value={value.stipend} onChange={(event) => set("stipend", event.target.value)}>
          <option>Any</option><option>Paid only</option><option>Unpaid OK</option>
        </select></label>
        {value.goal === "Internship" && <label>Published duration (months)<input className={FIELD} type="number" min="1" max="24"
          value={value.internshipDurationMonths ?? ""} onChange={(event) => set("internshipDurationMonths", event.target.value === "" ? null : Number(event.target.value))} /></label>}
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={value.freshersOnly} onChange={(event) => set("freshersOnly", event.target.checked)} />
        Only listings that explicitly welcome freshers
      </label>
    </div>
  );
}

function Evidence({ item }) {
  return (
    <li className="space-y-2 rounded-lg border border-[var(--border)] p-3">
      <p><a className="font-semibold underline" href={item.url} target="_blank" rel="noreferrer">{item.title}</a> · {item.company}</p>
      <p className="text-sm text-[var(--muted)]">
        {[item.location, MODES[item.workMode], item.payStatus === "paid" ? "Published pay" : item.payStatus === "unpaid" ? "Unpaid" : "Pay not verified"].filter(Boolean).join(" · ")}
        {" · "}Seen in discovery at {new Date(item.observedAt).toLocaleString()}
      </p>
      {!isPresent(item.matchScore) ? <p className="text-sm">Not enough evidence for a résumé skills score.</p> : (
        <p className="text-sm">Résumé skills: {item.matchScore}% of {item.matchEvidenceCount} published skills matched
          {item.matchedSkills.length > 0 ? ` (${item.matchedSkills.join(", ")})` : ""}. This is not an eligibility score.</p>
      )}
      {item.riskFlagged && <p className="text-sm">Review safety flags on the source before applying.</p>}
      {item.eligibility.status === "possible_blocker" && <p className="text-sm font-medium">Possible blocker in published requirements</p>}
      {item.eligibility.checks.length ? (
        <ul className="ml-5 list-disc text-sm">
          {item.eligibility.checks.map((check) => <li key={check.label}>
            {check.label}: {check.status === "match" ? "matches the information supplied" : check.status === "possible_blocker" ? "may not match" : "not checked against your profile"}.
            {" "}<q>{check.evidence}</q>
          </li>)}
        </ul>
      ) : <p className="text-sm">No hard eligibility requirements could be verified. Check the official listing.</p>}
      {item.applicationDeadline && <p className="text-sm">Published deadline: <time dateTime={item.applicationDeadline}>{item.applicationDeadline}</time>
        {item.applicationDeadlineEvidence && <> · <q>{item.applicationDeadlineEvidence}</q></>}</p>}
      <a className="text-sm underline" href={item.sourceUrl} target="_blank" rel="noreferrer">View published source</a>
    </li>
  );
}

export default function AgentJobPreferences({ onUseSearch }) {
  const [open, setOpen] = useState(false);
  const [jobAlerts, setJobAlerts] = useState(null);
  const [alertsError, setAlertsError] = useState("");
  const [workspace, setWorkspace] = useState(null);
  const [profile, setProfile] = useState(BLANK_PROFILE);
  const [searchForm, setSearchForm] = useState(null);
  const [selected, setSelected] = useState("");
  const [digest, setDigest] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const lock = useRef(false);

  const apply = useCallback((data) => {
    setWorkspace(data);
    setProfile(data.profile);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    API.get(BASE + "/alerts", { signal: controller.signal, skipRetry: true }).then(({ data }) => {
      if (!controller.signal.aborted) setJobAlerts(data);
    }).catch(() => {
      if (!controller.signal.aborted) setAlertsError("Could not check your in-app job alerts.");
    });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!open || workspace) return;
    const controller = new AbortController();
    API.get(BASE, { signal: controller.signal }).then(({ data }) => {
      if (!controller.signal.aborted) apply(data);
    }).catch((err) => {
      if (!controller.signal.aborted) setError(inputError(err, "Could not load job preferences."));
    });
    return () => controller.abort();
  }, [apply, open, workspace]);

  async function run(kind, operation) {
    if (lock.current) return;
    lock.current = true;
    setBusy(kind);
    setNotice("");
    setError("");
    try {
      await operation();
    } catch (err) {
      setError(inputError(err, "Couldn't complete that job preferences action. Try again."));
    } finally {
      lock.current = false;
      setBusy("");
    }
  }

  const refresh = () => run("reload", async () => {
    const { data } = await API.get(BASE);
    apply(data);
    setSearchForm(null);
    setSelected("");
    setDigest(null);
  });
  const saveProfile = (event) => {
    event.preventDefault();
    return run("profile", async () => {
      const { data } = await API.put(BASE + "/profile", { profile, revision: workspace.revision }, { skipRetry: true });
      apply(data);
      setDigest(null);
      setNotice("Job profile saved. Nothing was sent.");
    });
  };
  const clearProfile = () => run("clear-profile", async () => {
    const { data } = await API.delete(BASE + "/profile", { params: { revision: workspace.revision }, skipRetry: true });
    apply(data);
    setDigest(null);
    setNotice("Profile details cleared. Saved searches were kept.");
  });
  const saveSearch = (event) => {
    event.preventDefault();
    return run("search", async () => {
      const id = searchForm.id;
      const { data } = await API.put(BASE + "/searches/" + id, {
        revision: workspace.revision, label: searchForm.label, filters: searchForm.filters,
      }, { skipRetry: true });
      setWorkspace(data);
      setSearchForm(null);
      setSelected(id);
      setDigest(null);
      setNotice("Search filters saved.");
    });
  };
  const deleteSearch = (id) => run("delete", async () => {
    const { data } = await API.delete(BASE + "/searches/" + id, { params: { revision: workspace.revision }, skipRetry: true });
    setWorkspace(data);
    setSearchForm(null);
    setSelected("");
    setDigest(null);
    setNotice("Saved search removed. Campaigns and applications were not changed.");
  });
  const showDigest = () => run("digest", async () => {
    const { data } = await API.get(BASE + "/shortlist", { params: selected ? { search: selected } : {} });
    setDigest(data);
  });
  const reloadAlerts = async () => {
    const { data } = await API.get(BASE + "/alerts", { skipRetry: true });
    setJobAlerts(data);
    setAlertsError("");
  };
  const changeAlerts = (enabled) => run("alert-preference", async () => {
    await API.put(BASE + "/alerts", { enabled }, { skipRetry: true });
    setJobAlerts({ enabled, notices: [] });
    setAlertsError("");
    setNotice(enabled ? "In-app job alerts are on." : "In-app job alerts are off.");
    if (enabled) {
      try {
        await reloadAlerts();
      } catch {
        setAlertsError("Alerts are on, but the current notices could not load.");
      }
    }
  });
  const dismissAlert = (id) => run("dismiss-alert", async () => {
    const { data } = await API.post(BASE + "/alerts/dismiss", { ids: [id] }, { skipRetry: true });
    setJobAlerts((value) => ({ ...value, notices: value.notices.filter((item) => !data.dismissed.includes(item.id)) }));
    setNotice("In-app job alert dismissed.");
  });
  const current = workspace?.searches.find((item) => item.id === selected);
  const numeric = (field) => (event) => setProfile((last) => ({ ...last, [field]: event.target.value === "" ? null : Number(event.target.value) }));

  return (
    <section className="space-y-3" aria-label="Job preferences and workspace alerts">
      {jobAlerts?.enabled && jobAlerts.notices.length > 0 && (
        <aside className="space-y-2 rounded-xl border border-[var(--border)] p-3" aria-label="In-app job alerts">
          <h3 className="font-semibold">In-app job alerts ({jobAlerts.notices.length})</h3>
          <p className="text-sm text-[var(--muted)]">From your recently saved, verified openings. Check the employer before applying.</p>
          <ul className="space-y-2">
            {jobAlerts.notices.map((item) => (
              <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 text-sm">
                <div>
                  <a className="font-medium underline" href={item.url} target="_blank" rel="noreferrer">{item.title}</a>
                  {" · "}{item.company}
                  {item.applicationDeadline
                    ? <> · Published deadline: <time dateTime={item.applicationDeadline}>{item.applicationDeadline}</time></>
                    : <> · Recently seen</>}
                </div>
                <button type="button" className={BUTTON} disabled={!!busy}
                  aria-label={`Dismiss alert for ${item.title} at ${item.company}`} onClick={() => dismissAlert(item.id)}>Dismiss</button>
              </li>
            ))}
          </ul>
        </aside>
      )}
      <p className="sr-only" role="status">{notice}</p>
      {error && busy === "" && !open && <p role="alert" className="text-sm">{error}</p>}
      <details className="rounded-2xl border border-[var(--border)] p-4" onToggle={(event) => {
        if (event.target === event.currentTarget) setOpen(event.currentTarget.open);
      }}>
        <summary className="cursor-pointer text-xl font-semibold">Job profile, saved searches & daily shortlist</summary>
        <div className="mt-4 space-y-4">
          <fieldset className="space-y-2" disabled={!!busy}>
            <legend className="font-semibold">Workspace job alerts</legend>
            <p className="text-sm text-[var(--muted)]">Optional. Check up to six notices when you open Agent Mode. Uses your default profile filters and campaign results already seen in the last 24 hours. No scheduled searches, email or push notifications.</p>
            {alertsError && <p role="alert" className="text-sm">{alertsError}</p>}
            {jobAlerts ? <>
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={jobAlerts.enabled} onChange={(event) => changeAlerts(event.target.checked)} />
                Show job and deadline notices in Agent Mode
              </label>
              {jobAlerts.enabled && <>
                <button type="button" className={BUTTON} onClick={() => run("reload-alerts", reloadAlerts)}>Refresh in-app alerts</button>
                {jobAlerts.notices.length === 0 && !alertsError && <p className="text-sm">No unread notices in your recent results.</p>}
              </>}
            </> : !alertsError && <p className="text-sm">Checking your alert preference…</p>}
            {alertsError && <button type="button" className={BUTTON} onClick={() => run("reload-alerts", reloadAlerts)}>Try checking alerts again</button>}
          </fieldset>
        {error && <p role="alert" className="text-sm">{error}</p>}
        {notice && <p className="text-sm">{notice}</p>}
        {!workspace && !error && <p role="status">Loading saved job preferences…</p>}
        {error && <button type="button" className={BUTTON} disabled={!!busy} onClick={refresh}>Reload saved preferences</button>}
        {workspace && <>
          <details className="rounded-lg border border-[var(--border)] p-3">
            <summary className="cursor-pointer font-semibold">Reusable job profile</summary>
            <form className="mt-3 space-y-3" onSubmit={saveProfile}>
              <p className="text-sm text-[var(--muted)]">These optional details stay in this account. Simha only compares them against explicitly published requirements. It does not send them to employers.</p>
              <fieldset className="grid gap-3 sm:grid-cols-2" disabled={!!busy}>
                <label>Graduation year<input className={FIELD} type="number" min="1900" max="2100" step="1"
                  value={profile.graduationYear ?? ""} onChange={numeric("graduationYear")} /></label>
                <label>Years of relevant work experience<input className={FIELD} type="number" min="0" max="60" step="any"
                  value={profile.experienceYears ?? ""} onChange={numeric("experienceYears")} /></label>
                <label>Authorized to work in India<select className={FIELD}
                  value={profile.authorizedInIndia === null ? "" : String(profile.authorizedInIndia)}
                  onChange={(event) => setProfile({ ...profile, authorizedInIndia: event.target.value === "" ? null : event.target.value === "true" })}>
                  <option value="">Prefer not to say</option><option value="true">Yes</option><option value="false">No</option>
                </select></label>
                <label>Public portfolio URL<input className={FIELD} type="url" maxLength={500} value={profile.portfolioUrl}
                  onChange={(event) => setProfile({ ...profile, portfolioUrl: event.target.value })} /></label>
              </fieldset>
              <fieldset disabled={!!busy}>
                <legend className="font-medium">Default shortlist filters</legend>
                <Filters value={profile.preferences} onChange={(preferences) => setProfile({ ...profile, preferences })} />
              </fieldset>
              <div className="flex flex-wrap gap-2">
                <button className="btn-primary" disabled={!!busy} type="submit">{busy === "profile" ? "Saving profile…" : "Save profile"}</button>
                <button className={BUTTON} disabled={!!busy || workspace.revision === 0} type="button" onClick={clearProfile}>Clear saved profile</button>
              </div>
            </form>
          </details>

          <div className="space-y-2">
            <label className="block font-semibold">Saved searches<select className={FIELD} value={selected} disabled={!!busy}
              onChange={(event) => { setSelected(event.target.value); setDigest(null); setSearchForm(null); }}>
              <option value="">Use default profile filters</option>
              {workspace.searches.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
            </select></label>
            <div className="flex flex-wrap gap-2">
              <button type="button" className={BUTTON} disabled={!!busy || workspace.searches.length >= 12}
                onClick={() => setSearchForm({ id: crypto.randomUUID().replaceAll("-", ""), label: "", filters: workspace.profile.preferences })}>New saved search</button>
              {current && <>
                <button type="button" className={BUTTON} disabled={!!busy} onClick={() => setSearchForm(current)}>Edit saved search</button>
                <button type="button" className={BUTTON} disabled={!!busy} onClick={() => deleteSearch(current.id)}>Remove saved search</button>
                {onUseSearch && current.filters.goal !== "Any" && current.filters.role.length >= 2 && current.filters.locations.length > 0 && (
                  <button type="button" className={BUTTON} disabled={!!busy}
                    onClick={() => onUseSearch(current.filters)}>Use role and cities in a campaign</button>
                )}
              </>}
            </div>
          </div>

          {searchForm && <form className="space-y-3 rounded-lg border border-[var(--border)] p-3" onSubmit={saveSearch}>
            <fieldset disabled={!!busy} className="space-y-3">
              <label>Search name<input className={FIELD} value={searchForm.label} maxLength={60} required
                onChange={(event) => setSearchForm({ ...searchForm, label: event.target.value })} /></label>
              <Filters value={searchForm.filters} onChange={(filters) => setSearchForm({ ...searchForm, filters })} />
            </fieldset>
            <div className="flex gap-2">
              <button type="submit" className="btn-primary" disabled={!!busy}>{busy === "search" ? "Saving search…" : "Save search"}</button>
              <button type="button" className={BUTTON} disabled={!!busy} onClick={() => setSearchForm(null)}>Cancel edit</button>
            </div>
          </form>}

          <div className="space-y-2">
            <p className="text-sm text-[var(--muted)]">The shortlist uses official openings seen in your recent campaign searches, not a new web search. Deadlines are shown only when published. Opening the shortlist does not send anything.</p>
            <button type="button" className="btn-primary" disabled={!!busy} onClick={showDigest}>
              {busy === "digest" ? "Checking saved openings…" : "Show my shortlist & upcoming deadlines"}
            </button>
            {digest && <>
              <p className="text-sm text-[var(--muted)]">{digest.snapshotsUsed} current campaign searches in the last {digest.windowHours} hours.
                {" "}{digest.unverifiedLeadCount} unverified listings excluded. Recheck individual openings before applying.</p>
              {digest.shortlist.length ? <ul className="space-y-2" aria-label="Shortlisted openings">
                {digest.shortlist.map((item) => <Evidence key={item.url + item.title} item={item} />)}
              </ul> : <p role="status">No verified openings match these filters. Try broader filters or run Discover in a campaign.</p>}
              <h4 className="font-semibold">Upcoming published deadlines</h4>
              {digest.deadlineNotices.length ? <ul className="space-y-2" aria-label="Upcoming deadlines">
                {digest.deadlineNotices.map((item) => <Evidence key={item.url + item.title} item={item} />)}
              </ul> : <p className="text-sm">No upcoming dates were published for the matching results checked.</p>}
              {digest.filteredBlockers.length > 0 && <details>
                <summary className="cursor-pointer">Openings flagged for manual review</summary>
                <ul className="mt-2 space-y-2">{digest.filteredBlockers.map((item) => <Evidence key={item.url + item.title} item={item} />)}</ul>
              </details>}
            </>}
          </div>
        </>}
        </div>
      </details>
    </section>
  );
}
