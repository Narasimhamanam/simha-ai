import { useEffect, useState } from "react";
import API from "../services/api";

const locations = ["Guntur", "Vijayawada", "Amaravati"];

export default function AgentMode({ navigate }) {
  const [access, setAccess] = useState("loading");
  const [consented, setConsented] = useState(false);
  const [campaigns, setCampaigns] = useState([]);
  const [selected, setSelected] = useState("");
  const [drafts, setDrafts] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    API.get("/api/agent/home", { signal: controller.signal }).then(async ({ data }) => {
      const response = await API.get("/api/agent/campaigns", { signal: controller.signal });
      if (!controller.signal.aborted) {
        setConsented(data.consented);
        setCampaigns(response.data);
        setAccess("available");
      }
    }).catch(err => {
      if (!controller.signal.aborted) setAccess(err?.response?.data?.detail?.code === "PLAN_REQUIRED" ? "locked" : "error");
    });
    return () => controller.abort();
  }, []);

  async function run(operation) {
    setBusy(true);
    setError("");
    try {
      await operation();
    } catch {
      setError("Agent Mode could not complete this action. Please retry.");
    } finally {
      setBusy(false);
    }
  }

  function campaignSubmit(event) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    run(async () => {
      const { data } = await API.post("/api/agent/campaigns", {
        ...Object.fromEntries(form), locations: form.getAll("locations"),
      });
      setCampaigns(items => [data, ...items]);
      setDrafts([]);
      setSelected(data._id);
    });
  }

  function draftSubmit(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form));
    run(async () => {
      const { data } = await API.post("/api/agent/campaigns/" + selected + "/drafts", values);
      setDrafts(items => [...items, data]);
      form.reset();
    });
  }

  function review(event, draft) {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.currentTarget));
    const action = event.nativeEvent.submitter.value;
    run(async () => {
      const { data } = await API.post("/api/agent/drafts/" + draft._id + "/review", {
        ...values, action, revision: draft.revision,
      });
      setDrafts(items => items.map(item => item._id === draft._id ? { ...item, ...values, ...data } : item));
    });
  }

  return <main className="flex-1 overflow-auto bg-[var(--bg)] text-[var(--text)] p-5">
    <div className="mx-auto max-w-3xl space-y-5">
      <button className="btn-ghost" onClick={() => navigate("chat")}>Back to chat</button>
      <h1 className="text-3xl font-semibold">Agent Mode</h1>
      {access === "loading" && <p role="status">Checking Pro access.</p>}
      {access === "error" && <p role="alert">Could not check Pro access. Reopen Agent Mode to retry.</p>}
      {access === "locked" && <button className="btn-primary" onClick={() => navigate("pricing")}>Upgrade to Simha Pro</button>}
      {error && <p role="alert">{error}</p>}
      {access === "available" && <>
        <nav className="flex flex-wrap gap-3" aria-label="Agent tools">
          {[["email", "Email drafting"], ["calendar", "Calendar drafting"], ["url", "URL summarizer"]].map(([page, label]) =>
            <button className="btn-ghost" key={page} onClick={() => navigate(page)}>{label}</button>)}
        </nav>
        <h2 className="text-xl font-semibold">Job and internship outreach</h2>
        {!consented ? <>
          <p>Review each draft and its recipient before approving. Approval in this preview saves the draft for review.</p>
          <button className="btn-primary" disabled={busy} onClick={() => run(async () => {
            await API.post("/api/agent/consent");
            setConsented(true);
          })}>Accept and continue</button>
        </> : <>
          <form className="grid gap-3" onSubmit={campaignSubmit}>
            <label>Goal <select name="goal"><option>Internship</option><option>Job</option></select></label>
            <label>Role <input name="role" required minLength={2} maxLength={120} /></label>
            <fieldset><legend>Locations</legend>{locations.map(city => <label className="mr-4" key={city}>
              <input name="locations" type="checkbox" value={city} /> {city}
            </label>)}</fieldset>
            <label>Stipend <select name="stipend"><option>Any</option><option>Paid only</option><option>Unpaid OK</option></select></label>
            <label>Notes <textarea name="instructions" maxLength={1000} /></label>
            <button className="btn-primary" disabled={busy}>Create campaign</button>
          </form>
          {!campaigns.length && <p>No campaigns yet.</p>}
          {campaigns.map(item => <button key={item._id} className="btn-ghost" disabled={busy}
            aria-pressed={selected === item._id} onClick={() => run(async () => {
              const { data } = await API.get("/api/agent/campaigns/" + item._id + "/drafts");
              setDrafts(data);
              setSelected(item._id);
            })}>{item.role}</button>)}
          {selected && <section className="space-y-4">
            <h3 className="text-lg font-semibold">Draft review</h3>
            <form className="grid gap-2" onSubmit={draftSubmit}>
              <label>Company <input name="company" required minLength={2} maxLength={200} /></label>
              <label>Recipient <input name="recipient" type="email" required maxLength={254} /></label>
              <label>Public source URL <input name="source" type="url" required maxLength={2048} /></label>
              <label>Subject <input name="subject" required maxLength={200} /></label>
              <label>Body <textarea name="body" required maxLength={12000} /></label>
              <button className="btn-primary" disabled={busy}>Save draft</button>
            </form>
            {!drafts.length && <p>No drafts in this campaign.</p>}
            {drafts.map(draft => <form className="grid gap-2 rounded-xl border p-4" key={draft._id} onSubmit={event => review(event, draft)}>
              <p>{draft.company} � {draft.recipient} � {draft.status}</p>
              <a href={draft.source} target="_blank" rel="noreferrer">Recipient source</a>
              <label>Subject <input name="subject" defaultValue={draft.subject} required maxLength={200} readOnly={draft.status !== "Drafted"} /></label>
              <label>Body <textarea name="body" defaultValue={draft.body} required maxLength={12000} readOnly={draft.status !== "Drafted"} /></label>
              {draft.status === "Drafted" && <div className="flex flex-wrap gap-2">
                <button disabled={busy} value="edit">Save edits</button>
                <button disabled={busy} value="approve">Approve draft</button>
                <button disabled={busy} value="skip">Skip</button>
              </div>}
            </form>)}
          </section>}
        </>}
      </>}
    </div>
  </main>;
}

