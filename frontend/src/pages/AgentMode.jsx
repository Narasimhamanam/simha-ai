import { useCallback, useEffect, useRef, useState } from "react";
import API from "../services/api";
import CityMultiSelect from "../components/CityMultiSelect";
import { MAX_EMAIL_BATCH, prepareBatch, splitDiscoveryResults, toggleBatchSelection } from "../services/agentBatch";

const OAUTH_QUERY_KEYS = [
  "oauth", "code", "state", "scope", "authuser",
  "prompt", "error", "error_description", "hd", "iss", "session_state",
];

const EMPTY_CALENDAR = {
  title: "",
  start: "",
  end: "",
  timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Kolkata",
  guests: "",
  description: "",
};

export default function AgentMode({ navigate, onReauth }) {
  const [access, setAccess] = useState("loading");
  const [consented, setConsented] = useState(false);
  const [resumeMeta, setResumeMeta] = useState(null);
  const [gmailConnected, setGmailConnected] = useState(false);
  const [gmailEmail, setGmailEmail] = useState("");
  const [calendarConnected, setCalendarConnected] = useState(false);
  const [capabilities, setCapabilities] = useState({});
  const gmailReady = capabilities.gmail !== false;
  const calendarReady = capabilities.calendar !== false;
  const scheduleReady = capabilities.scheduledEmail === true;
  const gmailUsable = gmailConnected && gmailReady;
  const calendarUsable = calendarConnected && calendarReady;
  const [dailyCap, setDailyCap] = useState({ used: 0, limit: 25 });

  const [campaigns, setCampaigns] = useState([]);
  const [campaignCities, setCampaignCities] = useState([]);
  const [campaignLocationError, setCampaignLocationError] = useState("");
  const [selected, setSelected] = useState("");
  const [drafts, setDrafts] = useState([]);
  const [queue, setQueue] = useState([]);
  const [suppressions, setSuppressions] = useState([]);
  const [suppressionInput, setSuppressionInput] = useState("");
  const [templates, setTemplates] = useState([]);
  const [templateForm, setTemplateForm] = useState({ name: "", subject: "", body: "" });
  const [scheduleInputs, setScheduleInputs] = useState({});

  const [discovery, setDiscovery] = useState(null);
  const [selectedListings, setSelectedListings] = useState([]);
  const [selectedDrafts, setSelectedDrafts] = useState([]);
  const [batchReview, setBatchReview] = useState(null);
  const [batchResults, setBatchResults] = useState([]);
  const [prepareProgress, setPrepareProgress] = useState(null);
  const [draftForm, setDraftForm] = useState({
    company: "",
    recipient: "",
    recipientName: "",
    source: "",
    subject: "",
    body: "",
  });

  const [calendarForm, setCalendarForm] = useState(EMPTY_CALENDAR);
  const [calendarReview, setCalendarReview] = useState(null);
  const [calendarResult, setCalendarResult] = useState(null);

  const [busy, setBusy] = useState(false);
  const [statusMsg, setStatusMsg] = useState("");
  const [error, setError] = useState("");

  const [attempt, setAttempt] = useState(0);
  // Snapshot the callback before the effect removes the one-time data from the URL.
  const [oauthParams] = useState(() => new URLSearchParams(window.location.search));
  const oauthRequest = useRef(null);
  const oauthHandled = useRef(false);

  const loadWorkspace = useCallback(async (signal) => {
    const { data } = await API.get("/api/agent/home", { signal });
    if (signal.aborted) return;
    setAccess("available");
    setConsented(Boolean(data.consented));
    setResumeMeta(data.resume || null);
    setGmailConnected(Boolean(data.gmailConnected));
    setGmailEmail(data.gmailEmail || "");
    setCalendarConnected(Boolean(data.calendarConnected));
    setCapabilities(data.capabilities || {});
    setDailyCap({ used: data.dailyUsed || 0, limit: data.dailyLimit || 25 });
    const results = await Promise.allSettled([
      API.get("/api/agent/campaigns", { signal }),
      API.get("/api/agent/queue", { signal }),
      API.get("/api/agent/suppressions", { signal }),
      API.get("/api/agent/templates", { signal }),
    ]);
    if (signal.aborted) return;
    if (results[0].status === "fulfilled") setCampaigns(results[0].value.data || []);
    if (results[1].status === "fulfilled") setQueue(results[1].value.data || []);
    if (results[2].status === "fulfilled") setSuppressions(results[2].value.data || []);
    if (results[3].status === "fulfilled") setTemplates(results[3].value.data || []);
    if (results.slice(0, 2).some((result) => result.status === "rejected")) {
      setError("Could not load campaigns or the sending queue.");
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const params = oauthParams;
    const code = params.get("code");
    const state = params.get("state");
    const oauthKind = params.get("oauth");
    const oauthError = params.get("error");

    // Synchronously strip OAuth params & keep URL on /agent so refreshes stay inside Agent Mode
    if (!oauthHandled.current && (oauthKind === "gmail" || oauthKind === "calendar")) {
      const cleanUrl = new URL(window.location.href);
      for (const key of OAUTH_QUERY_KEYS) cleanUrl.searchParams.delete(key);
      cleanUrl.pathname = "/agent";
      window.history.replaceState(window.history.state, "", cleanUrl);
    }

    (async () => {
      if (!oauthHandled.current && (oauthKind === "gmail" || oauthKind === "calendar")) {
        await Promise.resolve();
        if (controller.signal.aborted) return;
        const service = oauthKind === "gmail" ? "Gmail" : "Google Calendar";
        if (oauthError === "access_denied") {
          if (!controller.signal.aborted) {
            setStatusMsg(`${service} authorization cancelled. You can continue using Agent Mode or connect anytime.`);
          }
        } else if (!code || !state || oauthError) {
          if (!controller.signal.aborted) {
            setError(`Could not connect ${service}. Use Connect to try again.`);
          }
        } else {
          try {
            // Authorization codes are single use; never retry an ambiguous exchange.
            oauthRequest.current ??= API.post(
              `/api/agent/${oauthKind}/callback`, { code, state }, { skipRetry: true },
            );
            const { data } = await oauthRequest.current;
            if (!controller.signal.aborted) {
              if (oauthKind === "gmail" && data?.email) setGmailEmail(data.email);
              setStatusMsg(`${service} connected${data?.email ? ` (${data.email})` : ""}.`);
            }
          } catch (cbErr) {
            if (!controller.signal.aborted) {
              const detail = cbErr?.response?.data?.detail;
              const msg = typeof detail === "string" ? detail : `Could not connect ${service}. Use Connect to try again.`;
              setError(msg);
            }
          }
        }
        if (!controller.signal.aborted) oauthHandled.current = true;
      }
      if (controller.signal.aborted) return;
      try {
        await loadWorkspace(controller.signal);
      } catch (err) {
        if (!controller.signal.aborted) {
          const status = err?.response?.status;
          const codeVal = err?.response?.data?.detail?.code;
          if (status === 403 && codeVal === "PLAN_REQUIRED") setAccess("locked");
          else if (status === 401) setAccess("expired");
          else setAccess("error");
        }
      }
    })();

    return () => controller.abort();
  }, [loadWorkspace, attempt, oauthParams]);

  async function run(operation, successText = "") {
    setBusy(true);
    setError("");
    setStatusMsg("");
    try {
      await operation();
      if (successText) setStatusMsg(successText);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      const msg = typeof detail === "string" ? detail : detail?.message || "Agent Mode could not complete this action. Please retry.";
      setError(msg);
      if (typeof detail === "string" && detail.includes("Google revoked or expired")) {
        if (detail.includes("Gmail")) {
          setGmailConnected(false);
          setGmailEmail("");
        } else {
          setCalendarConnected(false);
        }
      }
    } finally {
      setBusy(false);
    }
  }

  function handleResumeUpload(event) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    run(async () => {
      const { data } = await API.post("/api/agent/resume", form, {
        headers: { "Content-Type": "multipart/form-data" },
      });
      setResumeMeta(data);
      setBatchReview(null);
      setSelectedDrafts([]);
    }, "Résumé uploaded and text extracted.");
  }

  function handleResumeDelete() {
    run(async () => {
      await API.delete("/api/agent/resume");
      setResumeMeta(null);
      setBatchReview(null);
      setSelectedDrafts([]);
    }, "Résumé deleted.");
  }

  function campaignSubmit(event) {
    event.preventDefault();
    const formEl = event.currentTarget;
    const form = new FormData(formEl);
    if (!form.getAll("locations").length) {
      setCampaignLocationError("Pick at least one city for this campaign.");
      return;
    }
    run(async () => {
      const { data } = await API.post("/api/agent/campaigns", {
        ...Object.fromEntries(form),
        locations: form.getAll("locations"),
      });
      setCampaigns((items) => [data, ...items]);
      resetBatch();
      setDrafts([]);
      setQueue([]);
      setSelected(data._id);
      formEl.reset();
      setCampaignCities([]);
      setCampaignLocationError("");
    }, "Campaign created.");
  }

  async function selectCampaign(campaignId) {
    run(async () => {
      const [draftsRes, queueRes] = await Promise.all([
        API.get(`/api/agent/campaigns/${campaignId}/drafts`),
        API.get(`/api/agent/queue?campaign=${encodeURIComponent(campaignId)}`),
      ]);
      setDrafts(draftsRes.data || []);
      setQueue(queueRes.data || []);
      if (campaignId !== selected) resetBatch();
      setSelected(campaignId);
    });
  }

  function resetBatch() {
    setDiscovery(null);
    setSelectedListings([]);
    setSelectedDrafts([]);
    setBatchReview(null);
    setBatchResults([]);
  }

  function toggleSelection(setter, key) {
    setter((items) => toggleBatchSelection(items, key));
  }

  function handlePrepareBatch() {
    const listings = emailListings.filter((item) => selectedListings.includes(item.url)).slice(0, MAX_EMAIL_BATCH);
    if (!listings.length || busy || batchReview || !resumeMeta?.attachmentVersion) return;
    run(async () => {
      setPrepareProgress({ finished: 0, total: listings.length });
      let responses;
      try {
        responses = await prepareBatch(listings,
          ({ url }) => API.post(`/api/agent/campaigns/${selected}/discovery-drafts`, { url }, { timeout: 90000 }),
          (finished, total) => setPrepareProgress({ finished, total }),
        );
      } finally {
        setPrepareProgress(null);
      }
      const prepared = [...new Map(responses.flatMap((result) => (
        result.status === "fulfilled" ? [[result.value.data._id, result.value.data]] : []
      ))).values()];
      const ready = prepared.filter((draft) => ["Drafted", "Approved"].includes(draft.status));
      setDrafts((items) => [...items.filter((item) => !prepared.some((draft) => item._id === draft._id)), ...prepared]);
      setSelectedDrafts(ready.map((draft) => draft._id));
      setSelectedListings(listings.filter((_, index) => responses[index].status === "rejected").map(({ url }) => url));
      setBatchReview(null);
      setStatusMsg(`${ready.length} draft(s) ready to review. No email sent.`);
      const errors = responses.flatMap((result, index) => {
        if (result.status === "fulfilled") return [];
        const detail = result.reason?.response?.data?.detail;
        return [`${listings[index].name}: ${typeof detail === "string" ? detail : "could not prepare a draft"}`];
      });
      if (errors.length) setError(errors.join(" · "));
    });
  }

  function handleSendBatch() {
    if (!batchReview || busy || !gmailUsable || !gmailEmail || gmailEmail !== batchReview.senderEmail
      || resumeMeta?.attachmentVersion !== batchReview.resumeVersion
      || !batchReview.drafts.length || batchReview.drafts.length > MAX_EMAIL_BATCH) return;
    run(async () => {
      let response;
      try {
        response = await API.post(`/api/agent/campaigns/${selected}/send-batch`, {
          drafts: batchReview.drafts.map((draft) => ({ id: draft._id, revision: draft.revision })),
          resumeVersion: batchReview.resumeVersion,
          senderEmail: batchReview.senderEmail,
        }, { timeout: 150000 });
      } finally {
        setBatchReview(null);
        setSelectedDrafts([]);
        const [d, q, h] = await Promise.allSettled([
          API.get(`/api/agent/campaigns/${selected}/drafts`),
          API.get(`/api/agent/queue?campaign=${encodeURIComponent(selected)}`),
          API.get("/api/agent/home"),
        ]);
        if (d.status === "fulfilled") setDrafts(d.value.data || []);
        if (q.status === "fulfilled") setQueue(q.value.data || []);
        if (h.status === "fulfilled") {
          setGmailConnected(Boolean(h.value.data.gmailConnected));
          setGmailEmail(h.value.data.gmailEmail || "");
          setDailyCap({ used: h.value.data.dailyUsed, limit: h.value.data.dailyLimit });
        }
      }
      setBatchResults(response.data.results || []);
    });
  }

  function handleDiscoverCompanies() {
    const active = campaigns.find((c) => c._id === selected);
    if (!active) return;
    run(async () => {
      const { data } = await API.get("/api/agent/companies", {
        params: {
          role: active.role,
          goal: active.goal,
          locations: (active.locations || []).join(","),
        },
      });
      setDiscovery(data);
      setSelectedListings([]);
    });
  }

  function handleGenerateDraft() {
    if (!selected || !draftForm.company.trim()) {
      setError("Enter a company name first.");
      return;
    }
    run(async () => {
      const { data } = await API.post(`/api/agent/campaigns/${selected}/generate-draft`, {
        company: draftForm.company,
        companyUrl: draftForm.source,
        recipientName: draftForm.recipientName,
        recipientEmail: draftForm.recipient,
      });
      setDraftForm((prev) => ({
        ...prev,
        subject: data.subject || prev.subject,
        body: data.body || prev.body,
      }));
    }, "Draft generated from résumé and company details.");
  }

  function draftSubmit(event) {
    event.preventDefault();
    run(async () => {
      const { data } = await API.post(`/api/agent/campaigns/${selected}/drafts`, {
        company: draftForm.company,
        recipient: draftForm.recipient,
        source: draftForm.source,
        subject: draftForm.subject,
        body: draftForm.body,
      });
      setDrafts((items) => [...items, data]);
      setDraftForm({ company: "", recipient: "", recipientName: "", source: "", subject: "", body: "" });
    }, "Draft saved (verify recipient before approval).");
  }

  function handleVerifyRecipient(draftId) {
    run(async () => {
      await API.post(`/api/agent/drafts/${draftId}/verify-recipient`);
      setDrafts((items) => items.map((d) => (d._id === draftId ? { ...d, recipientVerified: true } : d)));
    }, "Recipient verified.");
  }

  function review(event, draft) {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.currentTarget));
    const action = event.nativeEvent.submitter.value;
    run(async () => {
      const { data } = await API.post(`/api/agent/drafts/${draft._id}/review`, {
        recipient: values.recipient,
        subject: values.subject,
        body: values.body,
        action,
        revision: draft.revision,
      });
      setDrafts((items) =>
        items.map((item) =>
          item._id === draft._id
            ? {
                ...item,
                recipient: data.recipient ?? values.recipient,
                subject: values.subject,
                body: values.body,
                status: data.status,
                revision: data.revision,
                recipientVerified: data.recipientVerified ?? item.recipientVerified,
              }
            : item
        )
      );
    }, action === "approve" ? "Draft approved." : action === "edit" ? "Edits saved (reapproval required before sending)." : "Draft skipped.");
  }

  function handleSendDraft(draftId) {
    run(async () => {
      const { data } = await API.post(`/api/agent/drafts/${draftId}/send`);
      const [draftsRes, queueRes] = await Promise.all([
        API.get(`/api/agent/campaigns/${selected}/drafts`),
        API.get(`/api/agent/queue?campaign=${encodeURIComponent(selected)}`),
      ]);
      setDrafts(draftsRes.data || []);
      setQueue(queueRes.data || []);
      setStatusMsg(
        data.status === "sent"
          ? "Message delivered via Gmail."
          : data.status === "review"
          ? "Delivery outcome uncertain — flagged for manual review to prevent duplicates."
          : `Queue status: ${data.status}`
      );
    });
  }

  function handleConnectOAuth(kind) {
    run(async () => {
      const { data } = await API.post(`/api/agent/${kind}/connect`, undefined, { skipRetry: true });
      if (data.authUrl) window.location.assign(data.authUrl);
      if (data.connected && kind === "gmail") {
        setGmailConnected(true);
        setGmailEmail(data.email || "");
      } else if (data.connected) setCalendarConnected(true);
    });
  }

  function handleDisconnectOAuth(kind) {
    run(async () => {
      await API.post(`/api/agent/${kind}/disconnect`);
      if (kind === "gmail") {
        setGmailConnected(false);
        setGmailEmail("");
      } else {
        setCalendarConnected(false);
      }
    }, `${kind === "gmail" ? "Gmail" : "Google Calendar"} disconnected.`);
  }

  function handleAddSuppression(event) {
    event.preventDefault();
    const email = suppressionInput.trim();
    if (!email) return;
    run(async () => {
      const { data } = await API.post("/api/agent/suppressions", { email, reason: "manual" });
      setSuppressions((items) => [data, ...items.filter((x) => x.email !== data.email)]);
      setSuppressionInput("");
    }, `Added ${email} to suppression list.`);
  }

  function handleRemoveSuppression(email) {
    run(async () => {
      await API.delete(`/api/agent/suppressions/${encodeURIComponent(email)}`);
      setSuppressions((items) => items.filter((x) => x.email !== email));
    }, `Removed ${email} from suppression list.`);
  }

  function handleSaveTemplate(event) {
    event.preventDefault();
    run(async () => {
      const { data } = await API.post("/api/agent/templates", templateForm);
      setTemplates((items) => [data, ...items]);
      setTemplateForm({ name: "", subject: "", body: "" });
    }, "Template saved.");
  }

  function handleDeleteTemplate(id) {
    run(async () => {
      await API.delete(`/api/agent/templates/${id}`);
      setTemplates((items) => items.filter((t) => t._id !== id));
    }, "Template deleted.");
  }

  function handleApplyTemplate(tpl) {
    const active = campaigns.find((c) => c._id === selected);
    const fill = (txt) =>
      txt
        .replaceAll("{{company}}", draftForm.company || "your team")
        .replaceAll("{{role}}", active?.role || "this role")
        .replaceAll("{{recipientName}}", draftForm.recipientName || "there");
    setDraftForm((prev) => ({ ...prev, subject: fill(tpl.subject), body: fill(tpl.body) }));
    setStatusMsg(`Applied template "${tpl.name}".`);
  }

  function handleCreateFollowUp(draftId) {
    run(async () => {
      const { data } = await API.post(`/api/agent/drafts/${draftId}/follow-up`, {});
      setDrafts((items) => [...items, data]);
    }, "Follow-up draft created (verify & approve before sending).");
  }

  function handleScheduleDraft(draftId) {
    const when = scheduleInputs[draftId];
    if (!when) {
      setError("Choose a date and time before scheduling.");
      return;
    }
    run(async () => {
      await API.post(`/api/agent/drafts/${draftId}/schedule`, { scheduledFor: when });
      const { data } = await API.get(`/api/agent/queue?campaign=${encodeURIComponent(selected)}`);
      setQueue(data || []);
    }, "Approved draft scheduled in queue.");
  }

  function handleProcessDueQueue() {
    run(async () => {
      const { data } = await API.post("/api/agent/queue/process-due");
      const [draftsRes, queueRes, homeRes] = await Promise.all([
        API.get(`/api/agent/campaigns/${selected}/drafts`),
        API.get(`/api/agent/queue?campaign=${encodeURIComponent(selected)}`),
        API.get("/api/agent/home"),
      ]);
      setDrafts(draftsRes.data || []);
      setQueue(queueRes.data || []);
      setDailyCap({ used: homeRes.data.dailyUsed || 0, limit: homeRes.data.dailyLimit || 25 });
      setStatusMsg(`Processed ${data.processed || 0} due job(s).`);
    });
  }

  function handleResolveQueue(itemId, resolution) {
    run(async () => {
      await API.post(`/api/agent/queue/${itemId}/resolve`, { resolution });
      const { data } = await API.get(`/api/agent/queue?campaign=${encodeURIComponent(selected)}`);
      setQueue(data || []);
    }, `Queue item marked as ${resolution}.`);
  }

  function handleRetryQueue(itemId) {
    run(async () => {
      await API.post(`/api/agent/queue/${itemId}/retry`);
      const { data } = await API.get(`/api/agent/queue?campaign=${encodeURIComponent(selected)}`);
      setQueue(data || []);
    });
  }

  function handleCalendarPrepare(event) {
    event.preventDefault();
    const guests = calendarForm.guests
      .split(",")
      .map((g) => g.trim())
      .filter(Boolean);
    setCalendarResult(null);
    setCalendarReview({
      title: calendarForm.title.trim(),
      start: calendarForm.start,
      end: calendarForm.end,
      timezone: calendarForm.timezone.trim(),
      guests,
      description: calendarForm.description.trim(),
      requestId: crypto.randomUUID().replaceAll("-", ""),
    });
  }

  function handleCalendarConfirm() {
    if (!calendarReview) return;
    run(async () => {
      const { data } = await API.post("/api/agent/calendar/events", {
        ...calendarReview,
        reviewed: true,
      });
      setCalendarResult(data);
      if (data.created) {
        setCalendarReview(null);
        setCalendarForm(EMPTY_CALENDAR);
      }
    }, "Calendar event created.");
  }

  const activeCampaign = campaigns.find((c) => c._id === selected);
  const { email: emailListings, website: websiteListings } = splitDiscoveryResults(discovery?.companies);
  const sendableDrafts = drafts.filter((draft) => draft.publishedApplication &&
    draft.resumeVersion === resumeMeta?.attachmentVersion && ["Drafted", "Approved"].includes(draft.status));
  const reviewedDrafts = sendableDrafts.filter((draft) => selectedDrafts.includes(draft._id));

  return (
    <main className="flex-1 overflow-auto bg-[var(--bg)] text-[var(--text)] p-5">
      <div className="mx-auto max-w-4xl space-y-6">
        <div className="flex items-center justify-between">
          <button className="btn-ghost" onClick={() => navigate("chat")}>
            Back to chat
          </button>
          <span className="text-xs text-[var(--muted)]">Pro Agent Workspace</span>
        </div>

        <h1 className="text-3xl font-semibold">Agent Mode</h1>

        {access === "loading" && <p role="status">Checking Pro access.</p>}
        {access === "expired" && (
          <section role="alert" className="rounded-2xl border border-[var(--border)] p-6 space-y-3">
            <h2 className="text-xl font-semibold">Session Expired</h2>
            <p className="text-sm text-[var(--muted)]">Your authentication session has expired. Sign in again to access Agent Mode.</p>
            <button className="btn-primary" onClick={() => onReauth?.()}>
              Sign in again
            </button>
          </section>
        )}
        {access === "error" && (
          <p role="alert">Could not check Pro access. <button className="btn-ghost" onClick={() => setAttempt(value => value + 1)}>Retry access check</button></p>
        )}
        {access === "locked" && (
          <section className="rounded-2xl border border-[var(--border)] p-6 space-y-3">
            <h2 className="text-xl font-semibold">Simha Pro Required</h2>
            <p className="text-sm text-[var(--muted)]">
              Agent Mode includes résumé-grounded outreach, company discovery, Gmail sending queue, and Calendar scheduling.
            </p>
            <button className="btn-primary" onClick={() => navigate("pricing")}>
              Upgrade to Simha Pro
            </button>
          </section>
        )}

        {error && (
          <p role="alert" className="rounded-xl border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-400">
            {error}
          </p>
        )}
        {statusMsg && (
          <p role="status" className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-3 text-sm text-emerald-400">
            {statusMsg}
          </p>
        )}

        {access === "available" && (
          <>
            <nav className="flex flex-wrap gap-3" aria-label="Agent tools">
              {[
                ["email", "Email drafting"],
                ["calendar", "Calendar drafting"],
                ["url", "URL summarizer"],
              ].map(([page, label]) => (
                <button className="btn-ghost" key={page} onClick={() => navigate(page)}>
                  {label}
                </button>
              ))}
            </nav>

            {!consented ? (
              <section className="rounded-2xl border border-[var(--border)] p-5 space-y-3">
                <h2 className="text-xl font-semibold">Job and internship outreach consent</h2>
                <p className="text-sm text-[var(--muted)]">
                  Every recipient must come from a verified public source, and every message requires your explicit approval before queuing or sending.
                </p>
                <button
                  className="btn-primary"
                  disabled={busy}
                  onClick={() =>
                    run(async () => {
                      await API.post("/api/agent/consent");
                      setConsented(true);
                    }, "Consent saved.")
                  }
                >
                  Accept and continue
                </button>
              </section>
            ) : (
              <>
                {/* 1. Connections & Résumé */}
                <section className="grid gap-4 md:grid-cols-2">
                  <div className="rounded-2xl border border-[var(--border)] p-4 space-y-3">
                    <h2 className="text-lg font-semibold">Résumé (PDF, DOCX, TXT · max 5 MB)</h2>
                    {resumeMeta ? (
                      <div className="space-y-2 text-sm">
                        <p>
                          <strong>{resumeMeta.fileName}</strong> ({resumeMeta.format?.toUpperCase()} ·{" "}
                          {Math.round((resumeMeta.fileSize || 0) / 1024)} KB · {resumeMeta.extractedLength} chars extracted)
                        </p>
                        <div className="flex gap-2">
                          <label className="btn-ghost cursor-pointer">
                            Replace résumé
                            <input type="file" hidden accept=".pdf,.docx,.txt" onChange={handleResumeUpload} disabled={busy} />
                          </label>
                          <button className="btn-ghost text-red-400" disabled={busy} onClick={handleResumeDelete}>
                            Delete résumé
                          </button>
                        </div>
                      </div>
                    ) : (
                      <label className="btn-primary inline-block cursor-pointer">
                        Upload résumé
                        <input type="file" hidden accept=".pdf,.docx,.txt" onChange={handleResumeUpload} disabled={busy} />
                      </label>
                    )}
                  </div>

                  <div className="rounded-2xl border border-[var(--border)] p-4 space-y-3">
                    <h2 className="text-lg font-semibold">Google Connections</h2>
                    {(!gmailReady || !calendarReady) && (
                      <p className="text-xs text-[var(--muted)]">
                        Some Google connections aren’t available yet. You can still draft emails and events.
                      </p>
                    )}
                    <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
                      <span>
                        Gmail (send only): {!gmailReady ? "Unavailable" : gmailConnected ? (gmailEmail ? `Connected (${gmailEmail})` : "Connected") : "Not connected"}
                      </span>
                      {gmailConnected ? (
                        <button className="btn-ghost" disabled={busy} onClick={() => handleDisconnectOAuth("gmail")}>
                          Disconnect Gmail
                        </button>
                      ) : (
                        <button className="btn-primary" disabled={busy || !gmailReady} onClick={() => handleConnectOAuth("gmail")}>
                          Connect Gmail
                        </button>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
                      <span>Calendar (events): {!calendarReady ? "Unavailable" : calendarConnected ? "Connected" : "Not connected"}</span>
                      {calendarConnected ? (
                        <button className="btn-ghost" disabled={busy} onClick={() => handleDisconnectOAuth("calendar")}>
                          Disconnect Calendar
                        </button>
                      ) : (
                        <button className="btn-primary" disabled={busy || !calendarReady} onClick={() => handleConnectOAuth("calendar")}>
                          Connect Calendar
                        </button>
                      )}
                    </div>
                    <p className="text-xs text-[var(--muted)]">
                      Shared daily IST send quota: {dailyCap.used} / {dailyCap.limit} sent today
                    </p>
                  </div>
                </section>

                {/* 2. Campaign Creation */}
                <section className="rounded-2xl border border-[var(--border)] p-4 space-y-4">
                  <h2 className="text-xl font-semibold">Outreach campaigns</h2>
                  <form className="grid gap-3" onSubmit={campaignSubmit}>
                    <label>
                      Goal{" "}
                      <select name="goal" className="ml-2 rounded border border-[var(--border)] bg-transparent p-1">
                        <option>Internship</option>
                        <option>Job</option>
                      </select>
                    </label>
                    <label>
                      Role{" "}
                      <input name="role" required minLength={2} maxLength={120} className="w-full rounded border border-[var(--border)] bg-transparent p-2" />
                    </label>
                    <CityMultiSelect
                      value={campaignCities}
                      error={campaignLocationError}
                      onChange={(cities) => {
                        setCampaignCities(cities);
                        setCampaignLocationError("");
                      }}
                    />
                    <label>
                      Stipend{" "}
                      <select name="stipend" className="ml-2 rounded border border-[var(--border)] bg-transparent p-1">
                        <option>Any</option>
                        <option>Paid only</option>
                        <option>Unpaid OK</option>
                      </select>
                    </label>
                    <label>
                      Notes{" "}
                      <textarea name="instructions" maxLength={1000} className="w-full rounded border border-[var(--border)] bg-transparent p-2" />
                    </label>
                    <button className="btn-primary w-fit" disabled={busy}>
                      Create campaign
                    </button>
                  </form>

                  <div className="flex flex-wrap gap-2">
                    {!campaigns.length && <p className="text-sm text-[var(--muted)]">No campaigns yet.</p>}
                    {campaigns.map((item) => (
                      <button
                        key={item._id}
                        className={selected === item._id ? "btn-primary" : "btn-ghost"}
                        disabled={busy}
                        aria-pressed={selected === item._id}
                        onClick={() => selectCampaign(item._id)}
                      >
                        {item.role} ({item.goal})
                      </button>
                    ))}
                  </div>
                </section>

                {/* 3. Company Discovery & Draft Composer */}
                {selected && activeCampaign && (
                  <section className="rounded-2xl border border-[var(--border)] p-4 space-y-5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h3 className="text-lg font-semibold">
                        Company discovery &amp; drafts · {activeCampaign.role}
                      </h3>
                      <button className="btn-ghost" disabled={busy} onClick={handleDiscoverCompanies}>
                        Discover companies
                      </button>
                    </div>

                    <p className="text-xs text-[var(--muted)]">
                      Search employer job boards and official careers pages for this role and cities. Coverage is not exhaustive.
                    </p>
                    {discovery?.message && (
                      <p role="status" className="text-xs text-[var(--muted)]">{discovery.message}</p>
                    )}
                    <section aria-label="Email applications" className="space-y-2">
                      <h4 className="font-semibold">Email applications</h4>
                      <p className="text-xs text-[var(--muted)]">
                        Only listings with a published application email appear here. Preparing drafts does not send anything.
                      </p>
                      {discovery && emailListings.length === 0 && (
                        <p className="text-sm">No published application emails found for this search.</p>
                      )}
                      {emailListings.length > 0 && (
                        <fieldset className="grid gap-2 sm:grid-cols-2">
                          <legend className="text-sm font-semibold">Choose listings to email ({selectedListings.length}/{MAX_EMAIL_BATCH})</legend>
                          {emailListings.map((c) => {
                            const checked = selectedListings.includes(c.url);
                            return (
                              <article key={c.url} className="rounded-xl border border-[var(--border)] p-3 text-sm space-y-2">
                                <label className="flex items-center gap-2 font-semibold">
                                  <input type="checkbox" checked={checked}
                                    disabled={busy || !!batchReview || (!checked && selectedListings.length >= MAX_EMAIL_BATCH)}
                                    onChange={() => toggleSelection(setSelectedListings, c.url)} />
                                  {c.name}
                                </label>
                                <p className="text-[var(--muted)]">{c.snippet}</p>
                                <p className="break-words text-xs">Published application email: {c.contacts[0].email}</p>
                                <a href={c.provenanceUrl || c.url} target="_blank" rel="noreferrer" className="underline">
                                  See official listing
                                </a>
                              </article>
                            );
                          })}
                        </fieldset>
                      )}
                    </section>
                    {selectedListings.length > 0 && (
                      <div className="space-y-2">
                        {!resumeMeta?.attachmentVersion && <p className="text-sm">Upload or replace your résumé above so Simha can attach the original file.</p>}
                        <button type="button" className="btn-primary"
                          disabled={busy || !!batchReview || !resumeMeta?.attachmentVersion} onClick={handlePrepareBatch}>
                          Prepare {selectedListings.length} tailored {selectedListings.length === 1 ? "draft" : "drafts"}
                        </button>
                      </div>
                    )}

                    {prepareProgress && (
                      <p role="status" className="text-sm">Preparing drafts: {prepareProgress.finished}/{prepareProgress.total}. No email sent.</p>
                    )}

                    {sendableDrafts.length > 0 && (
                      <section className="space-y-2 rounded-xl border border-[var(--border)] p-4" aria-label="Résumé outreach batch">
                        <h4 className="font-semibold">Select drafts for batch review</h4>
                        <p className="text-xs text-[var(--muted)]">Save any edits in Draft review first. You’ll see the exact messages and attachment before sending.</p>
                        {sendableDrafts.map((draft) => (
                          <label key={draft._id} className="flex gap-2 items-center text-sm">
                            <input type="checkbox" checked={selectedDrafts.includes(draft._id)}
                              disabled={busy || !!batchReview || (!selectedDrafts.includes(draft._id) && selectedDrafts.length >= MAX_EMAIL_BATCH)}
                              onChange={() => toggleSelection(setSelectedDrafts, draft._id)} />
                            {draft.company} · {draft.recipient}
                          </label>
                        ))}
                        <button type="button" className="btn-primary" disabled={busy || !reviewedDrafts.length || !!batchReview}
                          onClick={() => { setBatchResults([]); setBatchReview({
                            drafts: reviewedDrafts, senderEmail: gmailEmail, resumeVersion: resumeMeta.attachmentVersion,
                            resumeFileName: resumeMeta.fileName,
                          }); }}>
                          Review batch ({reviewedDrafts.length})
                        </button>
                      </section>
                    )}

                    {batchReview && (
                      <section aria-label="Review exact batch" className="rounded-xl border border-[var(--border)] p-4 space-y-3">
                        <h4 className="font-semibold">Review exact batch</h4>
                        <p className="text-sm">From: {batchReview.senderEmail || "No Gmail sender connected"}</p>
                        <p className="text-sm">Attachment on every email: <strong>{batchReview.resumeFileName}</strong></p>
                        <p className="text-xs text-[var(--muted)]">Up to {MAX_EMAIL_BATCH} per batch. Hourly and daily sending limits still apply; blocked emails won’t be sent later automatically.</p>
                        {batchReview.drafts.map((draft) => (
                          <article key={draft._id} className="rounded border border-[var(--border)] p-3 text-sm space-y-1">
                            <p><strong>{draft.company}</strong> · To: {draft.recipient}</p>
                            <a href={draft.source} target="_blank" rel="noreferrer" className="underline">Application email source</a>
                            <p>Subject: {draft.subject}</p>
                            <p className="whitespace-pre-wrap break-words">{draft.body}</p>
                          </article>
                        ))}
                        <div className="flex flex-wrap gap-2">
                          <button type="button" className="btn-primary"
                            disabled={busy || !gmailUsable || !gmailEmail || gmailEmail !== batchReview.senderEmail
                              || resumeMeta?.attachmentVersion !== batchReview.resumeVersion}
                            onClick={handleSendBatch}>
                            Approve &amp; send {batchReview.drafts.length} with résumé
                          </button>
                          <button type="button" className="btn-ghost" disabled={busy} onClick={() => setBatchReview(null)}>Back to drafts</button>
                        </div>
                        {!gmailUsable && <p className="text-sm">Connect Gmail above to send. Opening this review does not send anything.</p>}
                      </section>
                    )}

                    {batchResults.length > 0 && (
                      <section role="status" className="space-y-1 text-sm" aria-label="Batch results">
                        <h4 className="font-semibold">Batch results</h4>
                        {batchResults.map((result) => (
                          <p key={result.draftId}>{result.company}: {result.duplicate ? "Already in queue: " : ""}{result.status === "sent" ? "Accepted by Gmail" : result.status}
                            {result.error ? ` · ${result.error}` : ""}{result.status === "review" ? " · Check Sent mail before retrying." : ""}</p>
                        ))}
                      </section>
                    )}

                    {discovery && (
                      <section aria-label="Apply on company site" className="space-y-3">
                        <h4 className="font-semibold">Apply on company site</h4>
                        <p className="text-xs text-[var(--muted)]">These listings cannot be selected for email. Check the employer’s page before applying.</p>
                        {websiteListings.length === 0 && <p className="text-sm">No website-only listings found for this search.</p>}
                        {websiteListings.length > 0 && (
                          <div className="grid gap-2 sm:grid-cols-2">
                            {websiteListings.map((c) => (
                              <article key={c.url} className="rounded-xl border border-[var(--border)] p-3 text-sm space-y-2">
                                <h5 className="font-semibold">{c.name}</h5>
                                <p className="text-[var(--muted)]">{c.snippet}</p>
                                {c.trackerUrl && (
                                  <p className="text-xs">Tracker lead. Availability is not verified; check the employer’s page to see if it’s still open.</p>
                                )}
                                <div className="flex flex-wrap gap-3">
                                  <a href={c.url || c.provenanceUrl} target="_blank" rel="noreferrer" className="underline">
                                    {c.trackerUrl ? "Check employer page" : "Apply on employer site"}
                                  </a>
                                  {c.trackerUrl && <a href={c.trackerUrl} target="_blank" rel="noreferrer" className="underline">Tracker source</a>}
                                </div>
                              </article>
                            ))}
                          </div>
                        )}
                      </section>
                    )}

                    <details className="space-y-3">
                      <summary className="cursor-pointer font-semibold">Manual draft (optional)</summary>
                    <form className="grid gap-2" onSubmit={draftSubmit}>
                      <label>
                        Company{" "}
                        <input
                          required
                          minLength={2}
                          maxLength={200}
                          value={draftForm.company}
                          onChange={(e) => setDraftForm({ ...draftForm, company: e.target.value })}
                          className="w-full rounded border border-[var(--border)] bg-transparent p-2"
                        />
                      </label>
                      <div className="grid gap-2 sm:grid-cols-2">
                        <label>
                          Recipient email (from verified source){" "}
                          <input
                            type="email"
                            required
                            maxLength={254}
                            value={draftForm.recipient}
                            onChange={(e) => setDraftForm({ ...draftForm, recipient: e.target.value })}
                            className="w-full rounded border border-[var(--border)] bg-transparent p-2"
                          />
                        </label>
                        <label>
                          Recipient name (optional){" "}
                          <input
                            maxLength={200}
                            value={draftForm.recipientName}
                            onChange={(e) => setDraftForm({ ...draftForm, recipientName: e.target.value })}
                            className="w-full rounded border border-[var(--border)] bg-transparent p-2"
                          />
                        </label>
                      </div>
                      <label>
                        Public source URL{" "}
                        <input
                          type="url"
                          required
                          maxLength={2048}
                          value={draftForm.source}
                          onChange={(e) => setDraftForm({ ...draftForm, source: e.target.value })}
                          className="w-full rounded border border-[var(--border)] bg-transparent p-2"
                        />
                      </label>
                      <div className="flex flex-wrap gap-2 items-center">
                        <button type="button" className="btn-ghost" disabled={busy || !resumeMeta} onClick={handleGenerateDraft}>
                          {resumeMeta ? "Generate draft from résumé" : "Upload résumé to enable AI drafting"}
                        </button>
                        {templates.map((tpl) => (
                          <button
                            key={tpl._id}
                            type="button"
                            className="btn-ghost !py-1 !px-2 text-xs"
                            disabled={busy}
                            onClick={() => handleApplyTemplate(tpl)}
                          >
                            Apply: {tpl.name}
                          </button>
                        ))}
                      </div>
                      <label>
                        Subject{" "}
                        <input
                          required
                          maxLength={200}
                          value={draftForm.subject}
                          onChange={(e) => setDraftForm({ ...draftForm, subject: e.target.value })}
                          className="w-full rounded border border-[var(--border)] bg-transparent p-2"
                        />
                      </label>
                      <label>
                        Body{" "}
                        <textarea
                          required
                          rows={5}
                          maxLength={12000}
                          value={draftForm.body}
                          onChange={(e) => setDraftForm({ ...draftForm, body: e.target.value })}
                          className="w-full rounded border border-[var(--border)] bg-transparent p-2"
                        />
                      </label>
                      <button className="btn-primary w-fit" disabled={busy}>
                        Save draft
                      </button>
                    </form>

                    </details>

                    {/* Draft review list */}
                    <div className="space-y-3">
                      <h4 className="font-semibold">Draft review</h4>
                      {!drafts.length && <p className="text-sm text-[var(--muted)]">No drafts in this campaign.</p>}
                      {drafts.map((draft) => (
                        <form
                          className="grid gap-2 rounded-xl border border-[var(--border)] p-4"
                          key={`${draft._id}-${draft.revision}`}
                          onSubmit={(event) => review(event, draft)}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
                            <span>
                              <strong>{draft.company}</strong> · {draft.status} · rev {draft.revision}
                            </span>
                            <a href={draft.source} target="_blank" rel="noreferrer" className="underline text-xs">
                              Public provenance
                            </a>
                          </div>

                          <div className="flex flex-wrap items-center gap-2 text-xs">
                            <span>
                              Recipient status:{" "}
                              <strong>{draft.recipientVerified ? "Verified" : "Unverified (cannot send)"}</strong>
                            </span>
                            {!draft.recipientVerified && (draft.status === "Drafted" || draft.status === "Approved") && (
                              <button
                                type="button"
                                className="btn-ghost !py-1 !px-2"
                                disabled={busy}
                                onClick={() => handleVerifyRecipient(draft._id)}
                              >
                                Mark recipient verified
                              </button>
                            )}
                          </div>

                          <label className="text-xs">
                            Recipient
                            <input
                              name="recipient"
                              type="email"
                              defaultValue={draft.recipient}
                              required
                              maxLength={254}
                              readOnly={Boolean(batchReview) || draft.publishedApplication || draft.status === "Sent" || draft.status === "Skipped"}
                              className="mt-1 w-full rounded border border-[var(--border)] bg-transparent p-2 text-sm"
                            />
                          </label>
                          <label className="text-xs">
                            Subject
                            <input
                              name="subject"
                              defaultValue={draft.subject}
                              required
                              maxLength={200}
                              readOnly={Boolean(batchReview) || draft.status === "Sent" || draft.status === "Skipped"}
                              className="mt-1 w-full rounded border border-[var(--border)] bg-transparent p-2 text-sm"
                            />
                          </label>
                          <label className="text-xs">
                            Body
                            <textarea
                              name="body"
                              rows={4}
                              defaultValue={draft.body}
                              required
                              maxLength={12000}
                              readOnly={Boolean(batchReview) || draft.status === "Sent" || draft.status === "Skipped"}
                              className="mt-1 w-full rounded border border-[var(--border)] bg-transparent p-2 text-sm"
                            />
                          </label>

                          <div className="flex flex-wrap gap-2 pt-1">
                            {(draft.status === "Drafted" || draft.status === "Approved") && (
                              <button className="btn-ghost" disabled={busy || !!batchReview} value="edit">
                                {draft.status === "Approved" ? "Save edits (requires reapproval)" : "Save edits"}
                              </button>
                            )}
                            {draft.status === "Drafted" && (
                              <>
                                <button
                                  className="btn-primary"
                                  disabled={busy || !draft.recipientVerified || !!batchReview}
                                  value="approve"
                                  title={!draft.recipientVerified ? "Verify recipient first" : undefined}
                                >
                                  Approve final message
                                </button>
                                <button className="btn-ghost" disabled={busy || !!batchReview} value="skip">
                                  Skip
                                </button>
                              </>
                            )}
                            {draft.status === "Approved" && !draft.publishedApplication && (
                              <>
                                <button
                                  type="button"
                                  className="btn-primary"
                                  disabled={busy || !gmailUsable || !draft.recipientVerified || !!batchReview}
                                  onClick={() => handleSendDraft(draft._id)}
                                >
                                  {!gmailReady ? "Gmail sending unavailable" : gmailConnected ? "Queue & send via Gmail" : "Connect Gmail to send"}
                                </button>
                                {scheduleReady ? (
                                  <>
                                    <input
                                      type="datetime-local"
                                      aria-label="Schedule time"
                                      value={scheduleInputs[draft._id] || ""}
                                      onChange={(e) => setScheduleInputs((prev) => ({ ...prev, [draft._id]: e.target.value }))}
                                      className="rounded border border-[var(--border)] bg-transparent p-1.5 text-xs"
                                    />
                                    <button
                                      type="button"
                                      className="btn-ghost"
                                      disabled={busy || !gmailUsable || !draft.recipientVerified || !!batchReview}
                                      onClick={() => handleScheduleDraft(draft._id)}
                                    >
                                      Schedule send
                                    </button>
                                  </>
                                ) : (
                                  <span className="text-xs text-[var(--muted)]">Scheduled sending is off.</span>
                                )}
                              </>
                            )}
                            {draft.status === "Sent" && (
                              <button
                                type="button"
                                className="btn-ghost"
                                disabled={busy}
                                onClick={() => handleCreateFollowUp(draft._id)}
                              >
                                Create follow-up draft
                              </button>
                            )}
                          </div>
                        </form>
                      ))}
                    </div>

                    {/* Sending queue */}
                    <div className="space-y-2 pt-2 border-t border-[var(--border)]">
                      <div className="flex items-center justify-between gap-2">
                        <h4 className="font-semibold">Durable sending queue</h4>
                        {scheduleReady && (
                          <button type="button" className="btn-ghost !py-1 !px-2 text-xs" disabled={busy || !gmailUsable} onClick={handleProcessDueQueue}>
                            Process due jobs
                          </button>
                        )}
                      </div>
                      {!queue.length && <p className="text-xs text-[var(--muted)]">No queued or sent messages yet.</p>}
                      {queue.map((item) => (
                        <div key={item.id} className="rounded-xl border border-[var(--border)] p-3 text-xs space-y-1">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span>
                              <strong>{item.recipient}</strong> · {item.subject}
                            </span>
                            <span className="font-mono uppercase">{item.status} (attempts: {item.attempts})</span>
                          </div>
                          {item.lastError && <p className="text-red-400">{item.lastError}</p>}
                          {item.providerMessageId && <p className="text-[var(--muted)]">Gmail ID: {item.providerMessageId}</p>}
                          {item.status === "review" && (
                            <div className="flex gap-2 pt-1">
                              <button className="btn-ghost" disabled={busy} onClick={() => handleResolveQueue(item.id, "sent")}>
                                Confirm sent
                              </button>
                              <button className="btn-ghost" disabled={busy} onClick={() => handleResolveQueue(item.id, "failed")}>
                                Confirm not sent
                              </button>
                            </div>
                          )}
                          {(item.status === "queued" || item.status === "failed") && (
                            <button className="btn-ghost" disabled={busy} onClick={() => handleRetryQueue(item.id)}>
                              Retry send
                            </button>
                          )}
                        </div>
                      ))}
                    </div>
                  </section>
                )}

                {/* 4. Calendar Event Creation with Mandatory Review */}
                <section className="rounded-2xl border border-[var(--border)] p-4 space-y-3">
                  <h2 className="text-xl font-semibold">Schedule interview / follow-up (Google Calendar)</h2>
                  <form className="grid gap-2 sm:grid-cols-2" onSubmit={handleCalendarPrepare}>
                    <label className="sm:col-span-2">
                      Title{" "}
                      <input
                        required
                        value={calendarForm.title}
                        onChange={(e) => setCalendarForm({ ...calendarForm, title: e.target.value })}
                        className="w-full rounded border border-[var(--border)] bg-transparent p-2"
                      />
                    </label>
                    <label>
                      Start (ISO local){" "}
                      <input
                        type="datetime-local"
                        required
                        value={calendarForm.start}
                        onChange={(e) => setCalendarForm({ ...calendarForm, start: e.target.value })}
                        className="w-full rounded border border-[var(--border)] bg-transparent p-2"
                      />
                    </label>
                    <label>
                      End (ISO local){" "}
                      <input
                        type="datetime-local"
                        required
                        value={calendarForm.end}
                        onChange={(e) => setCalendarForm({ ...calendarForm, end: e.target.value })}
                        className="w-full rounded border border-[var(--border)] bg-transparent p-2"
                      />
                    </label>
                    <label>
                      Timezone{" "}
                      <input
                        required
                        value={calendarForm.timezone}
                        onChange={(e) => setCalendarForm({ ...calendarForm, timezone: e.target.value })}
                        className="w-full rounded border border-[var(--border)] bg-transparent p-2"
                      />
                    </label>
                    <label>
                      Guests (comma-separated emails){" "}
                      <input
                        value={calendarForm.guests}
                        onChange={(e) => setCalendarForm({ ...calendarForm, guests: e.target.value })}
                        className="w-full rounded border border-[var(--border)] bg-transparent p-2"
                      />
                    </label>
                    <label className="sm:col-span-2">
                      Description{" "}
                      <textarea
                        rows={2}
                        value={calendarForm.description}
                        onChange={(e) => setCalendarForm({ ...calendarForm, description: e.target.value })}
                        className="w-full rounded border border-[var(--border)] bg-transparent p-2"
                      />
                    </label>
                    <button className="btn-ghost w-fit" disabled={busy}>
                      Review event details
                    </button>
                  </form>

                  {calendarReview && (
                    <div className="rounded-xl border border-[var(--primary)] p-3 text-sm space-y-2">
                      <p className="font-semibold">Review event before creating</p>
                      <p>Title: {calendarReview.title}</p>
                      <p>
                        When: {calendarReview.start} to {calendarReview.end} ({calendarReview.timezone})
                      </p>
                      <p>Guests: {calendarReview.guests.length ? calendarReview.guests.join(", ") : "None"}</p>
                      <div className="flex gap-2">
                        <button
                          className="btn-primary"
                          disabled={busy || !calendarUsable}
                          onClick={handleCalendarConfirm}
                        >
                          {!calendarReady ? "Calendar connection unavailable" : calendarConnected ? "Confirm & create event" : "Connect Google Calendar first"}
                        </button>
                        <button className="btn-ghost" disabled={busy} onClick={() => setCalendarReview(null)}>
                          Edit
                        </button>
                      </div>
                    </div>
                  )}

                  {calendarResult?.htmlLink && (
                    <p className="text-sm">
                      Event created:{" "}
                      <a href={calendarResult.htmlLink} target="_blank" rel="noreferrer" className="underline">
                        Open in Google Calendar
                      </a>
                    </p>
                  )}
                </section>

                {/* 5. Templates & Recipient Suppression */}
                <section className="grid gap-4 md:grid-cols-2">
                  <div className="rounded-2xl border border-[var(--border)] p-4 space-y-3">
                    <h2 className="text-lg font-semibold">Email Templates</h2>
                    <form className="grid gap-2" onSubmit={handleSaveTemplate}>
                      <input
                        placeholder="Template name (e.g. Internship Intro)"
                        required
                        minLength={2}
                        value={templateForm.name}
                        onChange={(e) => setTemplateForm({ ...templateForm, name: e.target.value })}
                        className="rounded border border-[var(--border)] bg-transparent p-2 text-xs"
                      />
                      <input
                        placeholder="Subject (supports {{company}}, {{role}})"
                        required
                        value={templateForm.subject}
                        onChange={(e) => setTemplateForm({ ...templateForm, subject: e.target.value })}
                        className="rounded border border-[var(--border)] bg-transparent p-2 text-xs"
                      />
                      <textarea
                        rows={3}
                        placeholder="Body (supports {{company}}, {{role}}, {{recipientName}})"
                        required
                        value={templateForm.body}
                        onChange={(e) => setTemplateForm({ ...templateForm, body: e.target.value })}
                        className="rounded border border-[var(--border)] bg-transparent p-2 text-xs"
                      />
                      <button className="btn-ghost w-fit text-xs" disabled={busy}>
                        Save template
                      </button>
                    </form>
                    <div className="space-y-1 text-xs">
                      {templates.map((t) => (
                        <div key={t._id} className="flex items-center justify-between border border-[var(--border)] rounded px-2 py-1">
                          <span>{t.name}</span>
                          <button type="button" className="text-red-400" disabled={busy} onClick={() => handleDeleteTemplate(t._id)}>
                            Delete
                          </button>
                        </div>
                      ))}
                    </div>
                  </div>

                  <div className="rounded-2xl border border-[var(--border)] p-4 space-y-3">
                    <h2 className="text-lg font-semibold">Recipient Suppression List</h2>
                    <form className="flex gap-2" onSubmit={handleAddSuppression}>
                      <input
                        type="email"
                        placeholder="opt-out@company.com"
                        required
                        value={suppressionInput}
                        onChange={(e) => setSuppressionInput(e.target.value)}
                        className="flex-1 rounded border border-[var(--border)] bg-transparent p-2 text-xs"
                      />
                      <button className="btn-ghost text-xs" disabled={busy}>
                        Suppress
                      </button>
                    </form>
                    <div className="space-y-1 text-xs">
                      {!suppressions.length && <p className="text-[var(--muted)]">No suppressed recipients.</p>}
                      {suppressions.map((s) => (
                        <div key={s.email} className="flex items-center justify-between border border-[var(--border)] rounded px-2 py-1">
                          <span>{s.email}</span>
                          <button type="button" className="text-red-400" disabled={busy} onClick={() => handleRemoveSuppression(s.email)}>
                            Remove
                          </button>
                        </div>
                      ))}
                    </div>
                  </div>
                </section>
              </>
            )}
          </>
        )}
      </div>
    </main>
  );
}
