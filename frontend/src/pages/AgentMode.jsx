import { resumeWorkflow, steps } from "../services/workflowSteps";
import { useCallback, useEffect, useRef, useState } from "react";
import API from "../services/api";
import CityMultiSelect from "../components/CityMultiSelect";
import AgentActionText from "../components/AgentActionText";
import { GoogleConnectionPanel } from "../components/ConnectionStatus";
import { googleCallbackProvider, normalizeGoogleStatus } from "../services/googleConnectionState";
import OpeningEvidence from "../components/OpeningEvidence";
import AgentOpeningCheck from "../components/AgentOpeningCheck";
import AgentPortalPrep from "../components/AgentPortalPrep";
import AgentApplicationTracker from "../components/AgentApplicationTracker";
import AgentInterviewInvite from "../components/AgentInterviewInvite";
import AgentResumeTools from "../components/AgentResumeTools";
import AgentJobPreferences from "../components/AgentJobPreferences";
import AgentPortfolioButton from "../components/AgentPortfolioButton";
import { MAX_EMAIL_BATCH, isDraftEligibleForBatch, prepareBatch, splitDiscoveryResults, toggleBatchSelection } from "../services/agentBatch";

import AgentBatchStatus from "../components/AgentBatchStatus";
import AgentOutreachActions from "../components/AgentOutreachActions";
import { outreachReadiness, visibleWebsiteOpenings } from "../services/agentOutreachWorkflow";
import {
  canApprovePreview, findWebsiteApplication, isBatchInProgress, listingKey, listingTitle,
  mostRelevantBatch, normalizeWebsiteApplications, parseAgentTimestamp, readTabValue, writeTabValue,
} from "../services/persistedAgentBatches";

const CAMPAIGN_EDIT_LABELS = {
  goal: "Job type", role: "Role", locations: "Locations", compensation: "Compensation",
  instructions: "Instructions", sending_mode: "Sending mode", match_threshold: "Match threshold",
};
function campaignAuditLabel(event) {
  if (event.event === "paused") return "Delivery paused";
  if (event.event === "resumed") return "Delivery resumed";
  const labels = (event.categories || []).map((category) => CAMPAIGN_EDIT_LABELS[category]).filter(Boolean);
  return labels.length ? `Campaign edited: ${labels.join(", ")}` : "Campaign edited";
}

const CAMPAIGN_STORAGE = "simha-agent-selected-campaign";
const openingCheckKey = (campaignId, url, title) => JSON.stringify([campaignId, url, title || ""]);
const noLongerEligible = (result) => result?.status === "not_listed" || result?.contactStatus === "not_published";
const uncertainBatchKey = (id) => `simha-agent-unconfirmed-batch:${id}`;
const campaignPreviewKey = (id) => `simha-agent-preview:${id}`;
const invalidPreviewKey = (id) => `simha-agent-invalid-preview:${id}`;

async function loadSavedBatch(campaign, options = {}) {
  const { data } = await API.get(`/api/agent/campaigns/${campaign}/batches`, options);
  const latest = mostRelevantBatch(data);
  const pendingId = readTabValue(campaignPreviewKey(campaign));
  const batchId = isBatchInProgress(latest) ? latest.id : pendingId || latest?.id;
  if (!batchId) return null;
  try {
    return (await API.get(`/api/agent/batches/${batchId}`, options)).data;
  } catch (error) {
    if (pendingId === batchId && error?.response?.status === 404) {
      writeTabValue(campaignPreviewKey(campaign), "");
      return latest;
    }
    throw error;
  }
}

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
  const [chosenStep, setChosenStep] = useState(null);
  const [access, setAccess] = useState("loading");
  const [consented, setConsented] = useState(false);
  const [resumeMeta, setResumeMeta] = useState(null);
  const [gmailConnected, setGmailConnected] = useState(false);
  const [gmailEmail, setGmailEmail] = useState("");
  const [calendarConnected, setCalendarConnected] = useState(false);
  const [googleLegacy, setGoogleLegacy] = useState(false);
  const [capabilities, setCapabilities] = useState({});
  const [providerLeadsAvailable, setProviderLeadsAvailable] = useState(false);
  const [includeProviderLeads, setIncludeProviderLeads] = useState(false);
  const gmailReady = capabilities.gmail !== false;
  const calendarReady = capabilities.calendar !== false;
  const scheduleReady = capabilities.scheduledEmail === true;
  const gmailUsable = gmailConnected && gmailReady;
  const calendarUsable = calendarConnected && calendarReady;
  const [dailyCap, setDailyCap] = useState({ used: 0, limit: 25 });

  const [campaigns, setCampaigns] = useState([]);
  const [newCampaignPreset, setNewCampaignPreset] = useState(null);
  const campaignFormRef = useRef(null);
  const [openingChecks, setOpeningChecks] = useState({});
  const [campaignCities, setCampaignCities] = useState([]);
  const [campaignLocationError, setCampaignLocationError] = useState("");
  const [editingCampaign, setEditingCampaign] = useState(null);
  const [deletingCampaign, setDeletingCampaign] = useState(null);
  const [campaignDeliveryConfirm, setCampaignDeliveryConfirm] = useState(null);
  const [campaignReload, setCampaignReload] = useState(0);
  const [selected, setSelected] = useState("");
  const [drafts, setDrafts] = useState([]);
  const [queue, setQueue] = useState([]);
  const [suppressions, setSuppressions] = useState([]);
  const [suppressionInput, setSuppressionInput] = useState("");
  const [templates, setTemplates] = useState([]);
  const [templateForm, setTemplateForm] = useState({ name: "", subject: "", body: "" });
  const [scheduleInputs, setScheduleInputs] = useState({});

  const [discovery, setDiscovery] = useState(null);
  const [websiteExpanded, setWebsiteExpanded] = useState(false);
  const [discoveryFilters, setDiscoveryFilters] = useState({ workMode: "", fresherOnly: false, graduationYear: "", maxWeeks: "", deadlineDays: "" });
  const [selectedListings, setSelectedListings] = useState([]);
  const [selectedDrafts, setSelectedDrafts] = useState([]);
  const [persistedBatch, setPersistedBatch] = useState(null);
  const [batchUncertain, setBatchUncertain] = useState(false);
  const [batchRefreshError, setBatchRefreshError] = useState("");
  const [loadedBatchCampaign, setLoadedBatchCampaign] = useState("");
  const [invalidPreview, setInvalidPreview] = useState(false);
  const [websiteApplications, setWebsiteApplications] = useState([]);
  const [applicationsLoadError, setApplicationsLoadError] = useState("");
  const [loadedApplicationsCampaign, setLoadedApplicationsCampaign] = useState("");
  const approvalInFlight = useRef(false);
  const batchReview = persistedBatch?.status === "previewed";
  const batchInProgress = isBatchInProgress(persistedBatch);
  const [prepareProgress, setPrepareProgress] = useState(null);
  const [outreachError, setOutreachError] = useState("");
  const [batchDeliveryReason, setBatchDeliveryReason] = useState("");
  const [batchCapacity, setBatchCapacity] = useState(null);
  const outreachHeadingRef = useRef(null);
  const selectDraftsRef = useRef(null);
  const campaignModeRef = useRef(null);
  const exactReviewRef = useRef(null);
  const websiteHeadingRef = useRef(null);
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
  const [pendingAction, setPendingAction] = useState("");
  const operationLock = useRef(false);
  const resumeInputRef = useRef(null);
  const resumeUploadButtonRef = useRef(null);
  const [statusMsg, setStatusMsg] = useState("");
  const [error, setError] = useState("");

  const [attempt, setAttempt] = useState(0);
  // Snapshot the callback before the effect removes the one-time data from the URL.
  const [oauthParams] = useState(() => new URLSearchParams(window.location.search));
  const oauthRequest = useRef(null);
  const oauthHandled = useRef(false);

  const applyGoogleStatus = useCallback((response) => {
    const status = normalizeGoogleStatus(response);
    setGmailConnected(status.gmailConnected);
    setGmailEmail(status.email);
    setCalendarConnected(status.calendarConnected);
    setGoogleLegacy(status.legacy);
  }, []);

  const loadWorkspace = useCallback(async (signal) => {
    const { data } = await API.get("/api/agent/home", { signal });
    if (signal.aborted) return;
    setAccess("available");
    setConsented(Boolean(data.consented));
    setResumeMeta(data.resume || null);
    setGmailConnected(Boolean(data.gmailConnected));
    setGmailEmail(data.gmailEmail || "");
    setCalendarConnected(Boolean(data.calendarConnected));
    setGoogleLegacy(Boolean(data.gmailConnected || data.calendarConnected));
    setCapabilities(data.capabilities || {});
    setBatchDeliveryReason(data.outreachDeliveryReason || "");
    setBatchCapacity(data.batchCapacity || null);
    setProviderLeadsAvailable(data.contactProviderLeadsEnabled === true);
    setDailyCap({ used: data.dailyUsed || 0, limit: data.dailyLimit || 25 });
    const results = await Promise.allSettled([
      API.get("/api/agent/campaigns", { signal }),
      API.get("/api/agent/queue", { signal }),
      API.get("/api/agent/suppressions", { signal }),
      API.get("/api/agent/templates", { signal }),
      API.get("/api/agent/google/status", { signal, skipRetry: true }),
    ]);
    if (signal.aborted) return;
    if (results[0].status === "fulfilled") {
      const availableCampaigns = results[0].value.data || [];
      setCampaigns(availableCampaigns);
      const saved = readTabValue(CAMPAIGN_STORAGE);
      if (saved && availableCampaigns.some((campaign) => campaign._id === saved)) {
        const [draftResponse, queueResponse] = await Promise.allSettled([
          API.get(`/api/agent/campaigns/${saved}/drafts`, { signal }),
          API.get("/api/agent/queue", { params: { campaign: saved }, signal }),
        ]);
        if (signal.aborted) return;
        setSelected(saved);
        if (draftResponse.status === "fulfilled") setDrafts(draftResponse.value.data || []);
        if (queueResponse.status === "fulfilled") setQueue(queueResponse.value.data || []);
        else if (results[1].status === "fulfilled") setQueue(results[1].value.data || []);
      } else if (results[1].status === "fulfilled") {
        setQueue(results[1].value.data || []);
      }
    } else if (results[1].status === "fulfilled") {
      setQueue(results[1].value.data || []);
    }
    if (results[2].status === "fulfilled") setSuppressions(results[2].value.data || []);
    if (results[3].status === "fulfilled") setTemplates(results[3].value.data || []);
    if (results[4].status === "fulfilled") applyGoogleStatus(results[4].value.data);
    if (results.slice(0, 2).some((result) => result.status === "rejected")) {
      setError("Could not load campaigns or the sending queue.");
    }
  }, [applyGoogleStatus]);

  useEffect(() => {
    const controller = new AbortController();
    const params = oauthParams;
    const code = params.get("code");
    const state = params.get("state");
    const oauthKind = googleCallbackProvider(params.get("oauth"), state);
    const oauthError = params.get("error");

    // Synchronously strip OAuth params & keep URL on /agent so refreshes stay inside Agent Mode
    if (!oauthHandled.current && oauthKind) {
      const cleanUrl = new URL(window.location.href);
      for (const key of OAUTH_QUERY_KEYS) cleanUrl.searchParams.delete(key);
      cleanUrl.pathname = "/agent";
      window.history.replaceState(window.history.state, "", cleanUrl);
    }

    (async () => {
      if (!oauthHandled.current && oauthKind) {
        await Promise.resolve();
        if (controller.signal.aborted) return;
        const service = oauthKind === "google" ? "Google" : oauthKind === "gmail" ? "Gmail" : "Google Calendar";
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
              if (oauthKind === "google") applyGoogleStatus(data);
              else if (oauthKind === "gmail" && data?.email) setGmailEmail(data.email);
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
  }, [loadWorkspace, attempt, oauthParams, applyGoogleStatus]);

  async function run(operation, successText = "", action = "") {
    if (operationLock.current) return;
    operationLock.current = true;
    setBusy(true);
    setPendingAction(action);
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
      operationLock.current = false;
      setBusy(false);
      setPendingAction("");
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
      setSelectedDrafts([]);
      if (selectedListings.length) {
        setOutreachError("");
        focusWorkflow(outreachHeadingRef, "Review drafts");
      }
    }, "Résumé uploaded and text extracted.", "Uploading résumé…");
  }

  function applyActivatedResume(meta) {
    setResumeMeta(meta);
    setSelectedDrafts([]);
    setOutreachError("");
    if (selected) {
      if (batchReview) setInvalidPreview(true);
      setCampaignReload((version) => version + 1);
      void refreshAfterBatch(selected);
    }
  }

  function handleResumeDelete() {
    run(async () => {
      await API.delete("/api/agent/resume");
      setResumeMeta(null);
      setSelectedDrafts([]);
    }, "Résumé deleted.", "Deleting résumé…");
  }

  function clearCampaignForm() {
    setEditingCampaign(null);
    setCampaignCities([]);
    setCampaignLocationError("");
    setNewCampaignPreset(null);
  }

  function useSavedSearch(filters) {
    if (busy || !["Job", "Internship"].includes(filters.goal)) return;
    setEditingCampaign(null);
    setDeletingCampaign(null);
    setCampaignCities(filters.locations || []);
    setCampaignLocationError("");
    setNewCampaignPreset({
      goal: filters.goal, role: filters.role, stipend: filters.stipend,
      formKey: (newCampaignPreset?.formKey || 0) + 1,
    });
    setDiscoveryFilters((prev) => ({
      ...prev,
      fresherOnly: filters.freshersOnly === true,
      workMode: filters.workModes?.length === 1 ? filters.workModes[0] : "",
      maxWeeks: "",
    }));
    focusWorkflow(campaignFormRef, "Set up");
  }

  function startEditCampaign(campaign) {
    setDeletingCampaign(null);
    setCampaignDeliveryConfirm(null);
    setEditingCampaign(campaign);
    setCampaignCities(campaign.locations || []);
    setCampaignLocationError("");
    setError("");
    focusWorkflow(campaignModeRef, "Set up");
  }

  function requestCampaignDeliveryChange(campaign) {
    setDeletingCampaign(null);
    setCampaignDeliveryConfirm(campaign);
  }

  function applyCampaignDeliveryChange() {
    if (!campaignDeliveryConfirm || busy) return;
    const item = campaignDeliveryConfirm;
    const action = item.deliveryPaused ? "resume" : "pause";
    run(async () => {
      const { data } = await API.post(`/api/agent/campaigns/${item._id}/${action}`, {}, {
        params: { revision: item.revision ?? 0 }, skipRetry: true,
      });
      setCampaigns((items) => items.map((campaign) => campaign._id === item._id ? data : campaign));
      setCampaignDeliveryConfirm(null);
      if (selected === item._id) {
        setSelectedDrafts([]);
        setOutreachError("");
        if (batchReview) setInvalidPreview(true);
        writeTabValue(campaignPreviewKey(selected), "");
        setCampaignReload((value) => value + 1);
        await refreshAfterBatch(selected);
      }
    }, action === "pause" ? "Campaign paused. No new delivery can be approved."
      : "Campaign resumed. Nothing was sent; review and approve a new batch.", "Updating campaign delivery…");
  }

  async function refreshCampaignConflict(previous) {
    const { data } = await API.get("/api/agent/campaigns", { skipRetry: true });
    const latest = (data || []).find((item) => item._id === previous._id);
    const changed = !latest || (latest.revision ?? 0) !== (previous.revision ?? 0);
    setCampaigns(data || []);
    if (changed && previous._id === selected) {
      resetBatch();
      writeTabValue(campaignPreviewKey(selected), "");
      if (latest) {
        setCampaignReload((revision) => revision + 1);
        setDrafts((items) => items.filter((item) => item.status === "Sent"));
        await refreshAfterBatch(selected);
      } else {
        setSelected("");
        setDrafts([]);
        setQueue([]);
        writeTabValue(CAMPAIGN_STORAGE, "");
      }
    }
    return changed;
  }

  function campaignSubmit(event) {
    event.preventDefault();
    if (busy) return;
    const formEl = event.currentTarget;
    const form = new FormData(formEl);
    const locations = form.getAll("locations");
    if (!locations.length) {
      setCampaignLocationError("Pick at least one city for this campaign.");
      return;
    }
    const payload = { ...Object.fromEntries(form), locations, min_match_score: Number(form.get("min_match_score")) };
    const editing = editingCampaign;
    run(async () => {
      let data;
      try {
        ({ data } = editing
          ? await API.patch(`/api/agent/campaigns/${editing._id}`, { ...payload, revision: editing.revision ?? 0 }, { skipRetry: true })
          : await API.post("/api/agent/campaigns", payload, { skipRetry: true }));
      } catch (error) {
        if (editing && error?.response?.status === 409) {
          try {
            if (await refreshCampaignConflict(editing)) clearCampaignForm();
          } catch { /* Preserve values and original conflict if refresh also fails. */ }
        }
        throw error;
      }
      if (editing) {
        setCampaigns((items) => items.map((item) => item._id === editing._id ? data : item));
        if (editing._id === selected) {
          resetBatch();
          writeTabValue(campaignPreviewKey(selected), "");
          setCampaignReload((revision) => revision + 1);
          setDrafts((items) => items.filter((item) => item.status === "Sent"));
          setScheduleInputs({});
          setDraftForm({ company: "", recipient: "", recipientName: "", source: "", subject: "", body: "" });
          await refreshAfterBatch(selected);
        }
      } else {
        setCampaigns((items) => [data, ...items]);
        resetBatch();
        setDrafts([]);
        setQueue([]);
        writeTabValue(CAMPAIGN_STORAGE, data._id);
        setSelected(data._id);
        formEl.reset();
      }
      setDeletingCampaign(null);
      clearCampaignForm();
    }, editing ? "Campaign updated." : "Campaign created.", editing ? "Saving campaign…" : "Creating campaign…");
  }

  function deleteSelectedCampaign() {
    const campaign = deletingCampaign;
    if (!campaign || busy) return;
    run(async () => {
      try {
        await API.delete(`/api/agent/campaigns/${campaign._id}`, {
          params: { revision: campaign.revision ?? 0 }, skipRetry: true,
        });
      } catch (error) {
        if (error?.response?.status === 409) {
          try { await refreshCampaignConflict(campaign); } catch { /* Keep original conflict. */ }
          setDeletingCampaign(null);
        }
        throw error;
      }
      setCampaigns((items) => items.filter((item) => item._id !== campaign._id));
      setDeletingCampaign(null);
      if (editingCampaign?._id === campaign._id) clearCampaignForm();
      if (selected === campaign._id) {
        resetBatch();
        setSelected("");
        setDrafts([]);
        setQueue([]);
        writeTabValue(CAMPAIGN_STORAGE, "");
      }
      writeTabValue(campaignPreviewKey(campaign._id), "");
    }, "Campaign deleted.", "Deleting campaign…");
  }

  async function selectCampaign(campaignId) {
    if (busy) return;
    run(async () => {
      const [draftsRes, queueRes] = await Promise.all([
        API.get(`/api/agent/campaigns/${campaignId}/drafts`),
        API.get(`/api/agent/queue?campaign=${encodeURIComponent(campaignId)}`),
      ]);
      setDrafts(draftsRes.data || []);
      setQueue(queueRes.data || []);
      if (campaignId !== selected) resetBatch();
      writeTabValue(CAMPAIGN_STORAGE, campaignId);
      setSelected(campaignId);
    });
  }

  function resetBatch() {
    setDiscovery(null);
    setOpeningChecks({});
    setWebsiteExpanded(false);
    setOutreachError("");
    setSelectedListings([]);
    setSelectedDrafts([]);
    setPersistedBatch(null);
    setBatchUncertain(false);
    setInvalidPreview(false);
    setLoadedBatchCampaign("");
    setBatchRefreshError("");
    setWebsiteApplications([]);
    setApplicationsLoadError("");
    setLoadedApplicationsCampaign("");
  }

  function toggleSelection(setter, key) {
    setter((items) => toggleBatchSelection(items, key));
  }

  function handlePrepareBatch() {
    const listings = emailListings.filter((item) => selectedListings.includes(listingKey(item))
      && !noLongerEligible(openingChecks[openingCheckKey(selected, item.url, listingTitle(item))])).slice(0, MAX_EMAIL_BATCH);
    if (busy || outreach.prepareReasons.length || !listings.length) return;
    setOutreachError("");
    run(async () => {
      setPrepareProgress({ finished: 0, total: listings.length });
      let responses;
      try {
        responses = await prepareBatch(listings,
          (listing) => API.post(`/api/agent/campaigns/${selected}/discovery-drafts`,
            { url: listing.url, listingTitle: listingTitle(listing) || undefined }, { timeout: 90000 }),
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
      const recipients = new Set();
      setSelectedDrafts(ready.flatMap((draft) => {
        if (!draft.publishedApplication || draft.resumeVersion !== resumeMeta.attachmentVersion
          || !isDraftEligibleForBatch(draft, activeCampaign)) return [];
        const recipient = draft.recipient?.toLowerCase();
        if (!recipient || recipients.has(recipient)) return [];
        recipients.add(recipient);
        return [draft._id];
      }));
      setSelectedListings(listings.filter((_, index) => responses[index].status === "rejected").map(listingKey));
      setStatusMsg(`${ready.length} draft(s) prepared. No email sent.`);
      const errors = responses.flatMap((result, index) => {
        if (result.status === "fulfilled") return [];
        const detail = result.reason?.response?.data?.detail;
        return [`${listings[index].name}: ${typeof detail === "string" ? detail : "could not prepare a draft"}`];
      });
      const readyCount = recipients.size;
      if (errors.length) setOutreachError(errors.join(" · "));
      else if (!readyCount) setOutreachError("None of the prepared drafts are eligible for this batch. Check the published skills match, current résumé, and published recipient on each draft.");
      else if (readyCount < ready.length) setOutreachError(`${readyCount} ready for review. Other drafts had the same recipient or did not meet auto-send requirements.`);
      focusWorkflow(outreachHeadingRef, "Review drafts");
    }, "", "Preparing drafts…");
  }

  const applySavedBatch = useCallback((batch) => {
    setPersistedBatch(batch);
    const unconfirmed = batch?.status === "previewed" && Boolean(readTabValue(uncertainBatchKey(batch.id)));
    setBatchUncertain(Boolean(unconfirmed));
    setInvalidPreview(Boolean(batch?.status === "previewed" && readTabValue(invalidPreviewKey(batch.id))));
    if (batch?.id && batch.status !== "previewed") {
      writeTabValue(uncertainBatchKey(batch.id), "");
      writeTabValue(invalidPreviewKey(batch.id), "");
      if (batch.campaignId && readTabValue(campaignPreviewKey(batch.campaignId)) === batch.id) {
        writeTabValue(campaignPreviewKey(batch.campaignId), "");
      }
    }
  }, []);

  useEffect(() => {
    if (!selected) return;
    const controller = new AbortController();
    const signal = controller.signal;
    loadSavedBatch(selected, { signal }).then((batch) => {
      if (signal.aborted) return;
      setLoadedBatchCampaign(selected);
      applySavedBatch(batch);
    }).catch(() => {
      if (!signal.aborted) setBatchRefreshError("Could not load saved batches. Refresh before approving a new batch.");
    });
    API.get(`/api/agent/campaigns/${selected}/openings`, { signal }).then(({ data }) => {
      if (!signal.aborted && data) {
        setWebsiteExpanded(false);
        setDiscovery((current) => current || data);
      }
    }).catch(() => { /* Discovery still works with a fresh search. */ });
    API.get(`/api/agent/campaigns/${selected}/website-applications`, { signal }).then(({ data }) => {
      if (!signal.aborted) {
        setWebsiteApplications(normalizeWebsiteApplications(data));
        setLoadedApplicationsCampaign(selected);
      }
    }).catch(() => {
      if (!signal.aborted) setApplicationsLoadError("Could not load your application history. Refresh to try again.");
    });
    return () => controller.abort();
  }, [selected, campaignReload, applySavedBatch]);

  const refreshAfterBatch = useCallback(async (campaignId, signal) => {
    const [d, q, h] = await Promise.allSettled([
      API.get(`/api/agent/campaigns/${campaignId}/drafts`, { signal }),
      API.get("/api/agent/queue", { params: { campaign: campaignId }, signal }),
      API.get("/api/agent/home", { signal }),
    ]);
    if (signal?.aborted) return;
    if (d.status === "fulfilled") setDrafts(d.value.data || []);
    if (q.status === "fulfilled") setQueue(q.value.data || []);
    if (h.status === "fulfilled") {
      setGmailConnected(Boolean(h.value.data.gmailConnected));
      setGmailEmail(h.value.data.gmailEmail || "");
      setDailyCap({ used: h.value.data.dailyUsed || 0, limit: h.value.data.dailyLimit || 25 });
      setCapabilities(h.value.data.capabilities || {});
      setBatchDeliveryReason(h.value.data.outreachDeliveryReason || "");
      setBatchCapacity(h.value.data.batchCapacity || null);
    }
  }, []);

  const pollingBatchId = batchInProgress ? persistedBatch.id : "";
  useEffect(() => {
    if (!pollingBatchId || !selected || busy) return;
    const controller = new AbortController();
    let timer;
    const poll = async () => {
      const { signal } = controller;
      try {
        const { data } = await API.get(`/api/agent/batches/${pollingBatchId}`, { signal, timeout: 8000 });
        if (signal.aborted) return;
        setBatchRefreshError("");
        if (!isBatchInProgress(data)) {
          // Refresh the campaign before changing the status that stops this poll.
          await refreshAfterBatch(selected, signal);
          if (signal.aborted) return;
        }
        applySavedBatch(data);
        if (!isBatchInProgress(data)) return;
      } catch {
        if (signal.aborted) return;
        setBatchRefreshError("Could not refresh status. The approved batch may still be running.");
      }
      if (!signal.aborted) timer = setTimeout(poll, 3000);
    };
    timer = setTimeout(poll, 2500);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [selected, pollingBatchId, busy, applySavedBatch, refreshAfterBatch]);

  function focusWorkflow(ref, destination) {
    if (destination) setChosenStep(destination);
    requestAnimationFrame(() => {
      ref.current?.focus({ preventScroll: true });
      ref.current?.scrollIntoView({ block: "center" });
    });
  }

  function handleBatchPreview() {
    if (busy || campaignDeliveryPaused || outreach.previewReasons.length) return;
    setOutreachError("");
    run(async () => {
      try {
        const { data } = await API.post(`/api/agent/campaigns/${selected}/batches/preview`, {
          drafts: reviewedDrafts.map((draft) => ({ id: draft._id, revision: draft.revision })),
          resumeVersion: resumeMeta.attachmentVersion,
          senderEmail: gmailEmail,
        }, { skipRetry: true });
        writeTabValue(campaignPreviewKey(selected), data.id);
        applySavedBatch(data);
        focusWorkflow(exactReviewRef, "Review drafts");
      } catch (err) {
        const detail = err?.response?.data?.detail;
        setOutreachError(typeof detail === "string" ? detail : "Could not prepare the exact preview. Your drafts were not sent.");
        focusWorkflow(outreachHeadingRef, "Review drafts");
      }
    }, "", "Preparing exact preview…");
  }

  function handleApproveBatch() {
    const batch = persistedBatch;
    if (busy || approvalInFlight.current || deliveryAvailable === false || capacityChanged || invalidPreview || batchRefreshError || !canApprovePreview(batch, {
      gmailUsable, gmailEmail, attachmentVersion: resumeMeta?.attachmentVersion, uncertain: batchUncertain,
    })) return;
    approvalInFlight.current = true;
    setOutreachError("");
    // A lost response doesn't prove the server failed to approve. Persist the guard across reloads.
    writeTabValue(uncertainBatchKey(batch.id), "1");
    run(async () => {
      try {
        const { data } = await API.post(`/api/agent/batches/${batch.id}/approve`,
          { previewHash: batch.previewHash }, { timeout: 15000, skipRetry: true });
        if (data.status !== "previewed") writeTabValue(campaignPreviewKey(selected), "");
        applySavedBatch(data);
        if (!isBatchInProgress(data)) await refreshAfterBatch(selected);
      } catch (approvalError) {
        const status = approvalError?.response?.status;
        const detail = approvalError?.response?.data?.detail;
        if (status && status !== 408 && (status < 500 || (status === 503 && typeof detail === "string" && detail.includes("Batch delivery is paused")))) {
          writeTabValue(uncertainBatchKey(batch.id), "");
        } else {
          setBatchUncertain(true);
        }
        if (status === 409 || status === 429) {
          writeTabValue(invalidPreviewKey(batch.id), "1");
          setInvalidPreview(true);
        }
        try {
          const { data } = await API.get(`/api/agent/batches/${batch.id}`, { timeout: 8000 });
          applySavedBatch(data);
          if (data.status !== "previewed" && !isBatchInProgress(data)) await refreshAfterBatch(selected);
          if (data.status !== "previewed") {
            writeTabValue(campaignPreviewKey(selected), "");
            setBatchRefreshError("");
            return;
          }
        } catch {
          setBatchRefreshError("The saved batch status could not be confirmed. Check status again before approving.");
        }
        setOutreachError(typeof detail === "string" ? detail : "Could not confirm approval. No second approval request was sent.");
      } finally {
        approvalInFlight.current = false;
      }
    });
  }

  function handleCheckBatchStatus() {
    if (busy) return;
    run(async () => {
      try {
        const options = { timeout: 8000 };
        const { data: home } = await API.get("/api/agent/home", options);
        setCapabilities(home.capabilities || {});
        setBatchDeliveryReason(home.outreachDeliveryReason || "");
        setBatchCapacity(home.batchCapacity || null);
        setDailyCap({ used: home.dailyUsed || 0, limit: home.dailyLimit || 25 });
        let batch;
        try {
          batch = persistedBatch
            ? (await API.get(`/api/agent/batches/${persistedBatch.id}`, options)).data
            : await loadSavedBatch(selected, options);
        } catch (error) {
          if (error?.response?.status !== 404 || !persistedBatch) throw error;
          writeTabValue(campaignPreviewKey(selected), "");
          batch = await loadSavedBatch(selected, options);
        }
        applySavedBatch(batch);
        setLoadedBatchCampaign(selected);
        setBatchRefreshError("");
        if (batch && batch.status !== "previewed" && !isBatchInProgress(batch)) await refreshAfterBatch(selected);
        if (!campaignDeliveryPaused && home.capabilities?.outreachDelivery === true && batch?.deliveryAvailable !== false) {
          setOutreachError("");
          setStatusMsg("Email delivery is available. Nothing was sent.");
        }
      } catch {
        setBatchRefreshError("Could not confirm email delivery or batch status. Try checking again.");
      }
    }, "", "Checking email delivery…");
  }

  function handleBatchControl(action) {
    if (busy || !persistedBatch?.id ||
      (action === "cancel" ? !batchReview && !batchInProgress
        : action === "pause" ? persistedBatch.status !== "approved"
          : action === "resume" ? persistedBatch.status !== "paused" : true)) return;
    run(async () => {
      const { data } = await API.post(`/api/agent/batches/${persistedBatch.id}/${action}`, {}, { skipRetry: true });
      if (action === "cancel") writeTabValue(campaignPreviewKey(selected), "");
      applySavedBatch(data);
      setBatchRefreshError("");
      if (!isBatchInProgress(data)) await refreshAfterBatch(selected);
    }, batchReview ? "Preview cancelled. Drafts were not sent."
      : action === "pause" ? "Pause requested for emails that have not started."
        : action === "resume" ? "Approved batch resumed." : "Stop requested for emails that have not started.");
  }

  function handlePreviewResume() {
    if (busy || !batchReview || !persistedBatch?.id) return;
    run(async () => {
      const { data } = await API.get(`/api/agent/batches/${persistedBatch.id}/preview-resume`,
        { responseType: "blob", skipRetry: true });
      const url = URL.createObjectURL(data);
      const link = document.createElement("a");
      link.href = url;
      link.download = persistedBatch.resumeFileName || "Simha-resume";
      try {
        document.body.appendChild(link);
        link.click();
      } finally {
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    }, "Downloaded the résumé in this preview. No email was sent.", "Downloading attachment…");
  }

  function handleMarkApplied(listing) {
    if (busy || !selected || loadedApplicationsCampaign !== selected || findWebsiteApplication(websiteApplications, listing)) return;
    run(async () => {
      const { data } = await API.post(`/api/agent/campaigns/${selected}/website-applications`, {
        url: listing.url, listingTitle: listingTitle(listing) || undefined,
      }, { skipRetry: true });
      setWebsiteApplications((items) => [data, ...items.filter((item) => item._id !== data._id)]);
    }, "Marked as applied. No email or application was sent by Simha.");
  }

  function handleUndoApplied(application) {
    if (busy || !selected) return;
    run(async () => {
      await API.delete(`/api/agent/campaigns/${selected}/website-applications/${application._id}`, { skipRetry: true });
      setWebsiteApplications((items) => items.filter((item) => item._id !== application._id));
    }, "Removed from your website application history.");
  }

  function handleDiscoverCompanies() {
    const active = campaigns.find((c) => c._id === selected);
    if (!active) return;
    const optionalBounds = [[discoveryFilters.graduationYear, 2000, 2099], [discoveryFilters.deadlineDays, 1, 90],
      ...(active.goal === "Internship" ? [[discoveryFilters.maxWeeks, 1, 104]] : [])];
    if (optionalBounds.some(([value, min, max]) => value &&
        (!Number.isInteger(Number(value)) || Number(value) < min || Number(value) > max))) {
      setError("Check the whole-number ranges in Filter this search.");
      return;
    }
    run(async () => {
      const withProvider = providerLeadsAvailable && includeProviderLeads;
      setIncludeProviderLeads(false);
      const params = {
        ...(withProvider && { include_provider_leads: true }),
        ...(discoveryFilters.workMode && { work_mode: discoveryFilters.workMode }),
        ...(discoveryFilters.fresherOnly && { fresher_only: true }),
        ...(discoveryFilters.deadlineDays && { deadline_within_days: Number(discoveryFilters.deadlineDays) }),
        ...(discoveryFilters.graduationYear && { graduation_year: Number(discoveryFilters.graduationYear) }),
        ...(active.goal === "Internship" && discoveryFilters.maxWeeks && { max_internship_weeks: Number(discoveryFilters.maxWeeks) }),
      };
      const { data } = await API.post(`/api/agent/campaigns/${active._id}/discover`, {}, { skipRetry: true, params });
      setDiscovery(data);
      setOpeningChecks({});
      setWebsiteExpanded(false);
      setOutreachError("");
      setSelectedListings([]);
    }, "", "Discovering companies…");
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

  function handleConnectOAuth() {
    run(async () => {
      const { data } = await API.post("/api/agent/google/connect", undefined, { skipRetry: true });
      if (data.authUrl) window.location.assign(data.authUrl);
      else applyGoogleStatus(data);
    }, "", "Connecting Google…");
  }

  function handleDisconnectOAuth() {
    run(async () => {
      const { data } = await API.post("/api/agent/google/disconnect", undefined, { skipRetry: true });
      applyGoogleStatus(data);
    }, "Google disconnected from Agent Mode.", "Disconnecting Google…");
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
  const suggestedStep = resumeWorkflow({ selected: activeCampaign, resumeReady: resumeMeta?.attachmentVersion,
    connected: gmailUsable, queue, drafts, batch: persistedBatch });
  const step = chosenStep || suggestedStep;
  const pacedCampaign = activeCampaign?.outreach_mode === "auto_send";
  const needsPacedPdf = pacedCampaign && resumeMeta?.format?.toLowerCase() !== "pdf";
  const isCurrentlyEligible = (draft) => isDraftEligibleForBatch(draft, activeCampaign)
    && !noLongerEligible(openingChecks[openingCheckKey(selected, draft.listingUrl, draft.listingTitle)]);
  const reviewedDrafts = sendableDrafts.filter((draft) => selectedDrafts.includes(draft._id) && isCurrentlyEligible(draft));
  const selectedRecipients = new Set(reviewedDrafts.map((draft) => draft.recipient?.toLowerCase()));
  const campaignDeliveryPaused = activeCampaign?.deliveryPaused === true;
  const deliveryAvailable = campaignDeliveryPaused || persistedBatch?.deliveryAvailable === false || capabilities.outreachDelivery === false
    ? false : persistedBatch?.deliveryAvailable ?? capabilities.outreachDelivery;
  const outreach = outreachReadiness({
    selectionCount: selectedListings.length, readyCount: reviewedDrafts.length, preparedCount: sendableDrafts.length,
    hasResumeVersion: Boolean(resumeMeta?.attachmentVersion), gmailUsable, senderEmail: gmailEmail, needsPacedPdf,
    batchReview, batchInProgress, loadingBatchStatus: loadedBatchCampaign !== selected, batchRefreshError,
    deliveryAvailable, deliveryReason: campaignDeliveryPaused
      ? "This campaign is paused. Resume it before reviewing a new batch." : persistedBatch?.deliveryReason || batchDeliveryReason,
    capacity: persistedBatch?.capacity || batchCapacity,
  });


  const capacityChanged = Boolean(batchReview && Math.max(0, dailyCap.limit - dailyCap.used) < persistedBatch.items.length);

  return (
    <main className="workflow-page flex-1 min-w-0 overflow-auto bg-[var(--bg)] text-[var(--text)] p-5">
      <div className="mx-auto max-w-4xl space-y-6">
        <div role="status" aria-live="polite" className="sr-only">{pendingAction}</div>
        <div className="flex items-center justify-between">
          <button className="btn-ghost" onClick={() => navigate("chat")}>
            Back to chat
          </button>
          <span className="text-xs text-[var(--muted)]">Pro Agent Workspace</span>
        </div>

        <h1 className="text-3xl font-semibold">Agent Mode</h1>

        {access === "loading" && (
          <p role="status">
            <AgentActionText active>
              {attempt === 0 && googleCallbackProvider(oauthParams.get("oauth"), oauthParams.get("state"))
                ? "Finishing Google connection…" : "Checking Pro access…"}
            </AgentActionText>
          </p>
        )}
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
          <p role="alert">Could not check Pro access. <button className="btn-ghost" onClick={() => { setAccess("loading"); setAttempt(value => value + 1); }}>Retry access check</button></p>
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
            <details><summary>Other agent tools</summary><nav className="flex flex-wrap gap-3" aria-label="Agent tools">
              {[
                ["email", "Email drafting"],
                ["calendar", "Calendar drafting"],
                ["url", "URL summarizer"],
              ].map(([page, label]) => (
                <button className="btn-ghost" key={page} onClick={() => navigate(page)}>
                  {label}
                </button>
              ))}
            </nav></details>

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
                <nav aria-label="Job workspace sections" className="workflow-nav">
                  {steps.map((name, index) => <button key={name} type="button" aria-current={name === step ? "step" : undefined}
                    disabled={busy || (!activeCampaign && (index === 1 || index === 2))}
                    onClick={() => setChosenStep(name)}>{index < steps.indexOf(suggestedStep) && <span aria-label="Completed">✓ </span>}{name}</button>)}
                </nav>
                {step === "Set up" && <>
                {/* 1. Connections & Résumé */}
                <section className="grid gap-4 md:grid-cols-2">
                  <div className="rounded-2xl border border-[var(--border)] p-4 space-y-3">
                    <h2 className="text-lg font-semibold">Résumé (PDF, DOCX, TXT · max 5 MB)</h2>
                    {resumeMeta && (
                      <p className="text-sm break-words">
                        <strong>{resumeMeta.fileName}</strong> ({resumeMeta.format?.toUpperCase()} ·{" "}
                        {Math.round((resumeMeta.fileSize || 0) / 1024)} KB · {resumeMeta.extractedLength} chars extracted)
                      </p>
                    )}
                    <input ref={resumeInputRef} type="file" hidden accept=".pdf,.docx,.txt" onChange={handleResumeUpload} disabled={busy} />
                    <div className="flex flex-wrap gap-2">
                      <button ref={resumeUploadButtonRef} type="button" className={resumeMeta ? "btn-ghost" : "btn-primary"}
                        disabled={busy} aria-busy={pendingAction === "Uploading résumé…"} onClick={() => resumeInputRef.current?.click()}>
                        <AgentActionText active={pendingAction === "Uploading résumé…"}>
                          {pendingAction === "Uploading résumé…" ? pendingAction : resumeMeta ? "Replace résumé" : "Upload résumé"}
                        </AgentActionText>
                      </button>
                      {resumeMeta && (
                        <button type="button" className="btn-ghost text-red-400" disabled={busy} aria-busy={pendingAction === "Deleting résumé…"} onClick={handleResumeDelete}>
                          <AgentActionText active={pendingAction === "Deleting résumé…"}>
                            {pendingAction === "Deleting résumé…" ? pendingAction : "Delete résumé"}
                          </AgentActionText>
                        </button>
                      )}
                    </div>
                  </div>

                  <GoogleConnectionPanel
                    key={String(gmailConnected || calendarConnected)}
                    status={{ connected: gmailConnected || calendarConnected, gmailConnected, calendarConnected, email: gmailEmail, legacy: googleLegacy }}
                    available={gmailReady || calendarReady}
                    disabled={busy}
                    progress={pendingAction}
                    onConnect={handleConnectOAuth}
                    onDisconnect={handleDisconnectOAuth}
                  >
                    <p className="text-xs text-[var(--muted)]">
                      Shared daily IST send quota: {dailyCap.used} / {dailyCap.limit} sent today
                    </p>
                  </GoogleConnectionPanel>
                </section>
                </>}


                {step === "Set up" && <>
                <details><summary>Saved searches and preferences</summary><div id="job-preferences" className="scroll-mt-4"><AgentJobPreferences onUseSearch={useSavedSearch} /></div></details>

                {/* 2. Campaign Creation */}
                <section id="job-campaigns" className="scroll-mt-4 rounded-2xl border border-[var(--border)] p-4 space-y-4">
                  <h2 className="text-xl font-semibold">Outreach campaigns</h2>
                  <form key={editingCampaign?._id || `new-campaign-${newCampaignPreset?.formKey || 0}`} ref={campaignFormRef} tabIndex={-1} className="grid gap-3" onSubmit={campaignSubmit}
                    aria-label={editingCampaign ? "Edit campaign" : "Create campaign"}>
                    <h3 className="font-semibold">{editingCampaign ? `Edit campaign: ${editingCampaign.role}` : "New campaign"}</h3>
                    <fieldset disabled={busy} className="grid gap-3">
                    <label>
                      Goal{" "}
                      <select name="goal" defaultValue={editingCampaign?.goal || newCampaignPreset?.goal || "Internship"} className="ml-2 rounded border border-[var(--border)] bg-transparent p-1">
                        <option>Internship</option>
                        <option>Job</option>
                      </select>
                    </label>
                    <label>
                      Role{" "}
                      <input name="role" defaultValue={editingCampaign?.role || newCampaignPreset?.role || ""} required minLength={2} maxLength={120} className="w-full rounded border border-[var(--border)] bg-transparent p-2" />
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
                      <select name="stipend" defaultValue={editingCampaign?.stipend || newCampaignPreset?.stipend || "Any"} className="ml-2 rounded border border-[var(--border)] bg-transparent p-1">
                        <option>Any</option>
                        <option>Paid only</option>
                        <option>Unpaid OK</option>
                      </select>
                    </label>
                    <label>
                      Outreach mode{" "}
                      <select ref={campaignModeRef} name="outreach_mode" defaultValue={editingCampaign?.outreach_mode || "draft_only"}
                        className="ml-2 rounded border border-[var(--border)] bg-transparent p-1" aria-describedby="outreach-mode-help">
                        <option value="draft_only">Draft only (review and send manually)</option>
                        <option value="auto_send">Auto-send after approval</option>
                      </select>
                    </label>
                    <p id="outreach-mode-help" className="text-xs text-[var(--muted)]">
                      Discovery never sends email. In auto-send mode, only emails you approve in an exact batch are queued, roughly 2–5 minutes apart, within hourly and daily limits.
                    </p>
                    <label>
                      Minimum résumé match score (0–100){" "}
                      <input name="min_match_score" type="number" required min={0} max={100} step={1}
                        defaultValue={editingCampaign?.min_match_score ?? 50} className="w-20 rounded border border-[var(--border)] bg-transparent p-1"
                        aria-describedby="match-score-help" />
                    </label>
                    <p id="match-score-help" className="text-xs text-[var(--muted)]">
                      This minimum applies to auto-send batches. Listings without enough published skills can still be reviewed, but aren’t eligible for auto-send.
                    </p>
                    <label>
                      Notes{" "}
                      <textarea name="instructions" defaultValue={editingCampaign?.instructions || ""} maxLength={1000} className="w-full rounded border border-[var(--border)] bg-transparent p-2" />
                    </label>
                    </fieldset>
                    <div className="flex flex-wrap gap-2">
                      <button className="btn-primary w-fit" disabled={busy}
                        aria-busy={["Saving campaign…", "Creating campaign…"].includes(pendingAction)}>
                        <AgentActionText active={["Saving campaign…", "Creating campaign…"].includes(pendingAction)}>
                          {["Saving campaign…", "Creating campaign…"].includes(pendingAction)
                            ? pendingAction : editingCampaign ? "Save campaign changes" : "Create campaign"}
                        </AgentActionText>
                      </button>
                      {editingCampaign && <button type="button" className="btn-ghost" disabled={busy} onClick={clearCampaignForm}>Cancel edit</button>}
                    </div>
                  </form>

                  <div className="flex flex-wrap gap-2">
                    {!campaigns.length && <p className="text-sm text-[var(--muted)]">No campaigns yet.</p>}
                    {campaigns.map((item) => (
                      <div key={item._id} className="flex flex-wrap items-center gap-1 rounded-lg border border-[var(--border)] p-1">
                        <button type="button" className={selected === item._id ? "btn-primary" : "btn-ghost"}
                          disabled={busy} aria-pressed={selected === item._id} onClick={() => selectCampaign(item._id)}>
                          {item.role} ({item.goal})
                        </button>
                        <details><summary className="cursor-pointer">Campaign</summary>
                        <button type="button" className="btn-ghost" disabled={busy}
                          aria-label={`Edit campaign: ${item.role}`} onClick={() => startEditCampaign(item)}>Edit</button>
                        <button type="button" className="btn-ghost text-red-400" disabled={busy}
                          aria-label={`Delete campaign: ${item.role}`} onClick={() => {
                            setCampaignDeliveryConfirm(null);
                            setDeletingCampaign(item);
                          }}>Delete</button>
                        {item.deliveryPaused && <span className="text-xs text-amber-300 px-1">Delivery paused</span>}
                        <button type="button" className="btn-ghost" disabled={busy}
                          aria-label={`${item.deliveryPaused ? "Resume" : "Pause"} email delivery for ${item.role}`}
                          onClick={() => requestCampaignDeliveryChange(item)}>
                          {item.deliveryPaused ? "Resume delivery" : "Pause delivery"}
                        </button></details>
                      </div>
                    ))}
                  </div>
                  {campaignDeliveryConfirm && (
                    <section aria-labelledby="confirm-campaign-delivery" className="rounded-xl border border-[var(--border)] p-3 space-y-2">
                      <h3 id="confirm-campaign-delivery" className="font-semibold">
                        {campaignDeliveryConfirm.deliveryPaused ? "Resume" : "Pause"} email delivery for {campaignDeliveryConfirm.role}?
                      </h3>
                      <p className="text-sm">{campaignDeliveryConfirm.deliveryPaused
                        ? "Resuming allows a fresh review and approval. It does not restart old approvals or send anything."
                        : "Pause stops unsent work and blocks new approvals. Email already sent or being handed to Gmail cannot be recalled. Prepare and review drafts again when you resume."}</p>
                      <div className="flex flex-wrap gap-2">
                        <button type="button" className="btn-ghost" disabled={busy} onClick={() => setCampaignDeliveryConfirm(null)}>Keep current setting</button>
                        <button type="button" className="btn-primary" disabled={busy} onClick={applyCampaignDeliveryChange}>
                          {campaignDeliveryConfirm.deliveryPaused ? "Resume, without sending" : "Pause and stop unsent emails"}
                        </button>
                      </div>
                    </section>
                  )}
                  {Array.isArray(activeCampaign?.deliveryAudit) && activeCampaign.deliveryAudit.length > 0 && (
                    <details className="text-xs">
                      <summary className="cursor-pointer font-semibold">Campaign activity</summary>
                      <ol className="mt-2 space-y-1">
                        {activeCampaign.deliveryAudit.slice(-12).map((event, index) => (
                          <li key={index}>
                            {campaignAuditLabel(event)}
                            {event.at && ` · ${new Date(parseAgentTimestamp(event.at)).toLocaleString()}`}
                          </li>
                        ))}
                      </ol>
                    </details>
                  )}
                  {deletingCampaign && (
                    <section aria-labelledby="confirm-delete-campaign" className="rounded-xl border border-[var(--border)] p-3 space-y-2">
                      <h3 id="confirm-delete-campaign" className="font-semibold">Delete {deletingCampaign.role} campaign?</h3>
                      <p className="text-sm">This removes the campaign from Agent Mode. Emails already sent cannot be recalled.</p>
                      <div className="flex flex-wrap gap-2">
                        <button type="button" className="btn-ghost" disabled={busy} onClick={() => setDeletingCampaign(null)}>Keep campaign</button>
                        <button type="button" className="btn-ghost text-red-400" disabled={busy}
                          aria-busy={pendingAction === "Deleting campaign…"} onClick={deleteSelectedCampaign}>
                          <AgentActionText active={pendingAction === "Deleting campaign…"}>
                            {pendingAction === "Deleting campaign…" ? pendingAction : "Confirm delete campaign"}
                          </AgentActionText>
                        </button>
                      </div>
                    </section>
                  )}
                </section>
                </>}

                {step === "Set up" && activeCampaign && resumeMeta?.attachmentVersion && gmailUsable && <button className="btn-primary" onClick={() => setChosenStep("Discover jobs")}>Discover jobs</button>}
                {step === "Review drafts" && !drafts.length && <p role="status">Prepare drafts from selected job listings first.</p>}
                {/* 3. Company Discovery & Draft Composer */}
                {selected && activeCampaign && (
                  <section className="rounded-2xl border border-[var(--border)] p-4 space-y-5">
                {step === "Discover jobs" && <>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h3 className="text-lg font-semibold">
                        Company discovery &amp; drafts · {activeCampaign.role}
                      </h3>
                      <button className={selectedListings.length ? "btn-ghost" : "btn-primary"} disabled={busy} onClick={handleDiscoverCompanies} aria-busy={pendingAction === "Discovering companies…"}>
                        <AgentActionText active={pendingAction === "Discovering companies…"}>{pendingAction === "Discovering companies…" ? pendingAction : "Discover companies"}</AgentActionText>
                      </button>
                    </div>

                    <p className="text-xs text-[var(--muted)]">
                      Search employer job boards and official careers pages for this role and cities. Coverage is not exhaustive.
                    </p>
                    <details className="rounded border border-[var(--border)] p-2">
                      <summary className="cursor-pointer font-semibold text-sm">Filter this search</summary>
                      <fieldset disabled={busy} className="grid gap-2 sm:grid-cols-2 text-sm mt-2">
                        <label>Work mode{" "}
                          <select className="rounded border border-[var(--border)] bg-transparent p-1"
                            value={discoveryFilters.workMode} onChange={(e) => setDiscoveryFilters((p) => ({ ...p, workMode: e.target.value }))}>
                            <option value="">Any</option><option value="remote">Remote</option>
                            <option value="hybrid">Hybrid</option><option value="on_site">Onsite</option>
                          </select>
                        </label>
                        <label><input type="checkbox" checked={discoveryFilters.fresherOnly}
                          onChange={(e) => setDiscoveryFilters((p) => ({ ...p, fresherOnly: e.target.checked }))} /> Freshers explicitly eligible</label>
                        <label>Graduation year{" "}
                          <input type="number" inputMode="numeric" min="2000" max="2099" step="1"
                            className="w-24 rounded border border-[var(--border)] bg-transparent p-1" value={discoveryFilters.graduationYear}
                            onChange={(e) => setDiscoveryFilters((p) => ({ ...p, graduationYear: e.target.value }))} />
                        </label>
                        <label>Deadline within days{" "}
                          <input type="number" inputMode="numeric" min="1" max="90" step="1"
                            className="w-20 rounded border border-[var(--border)] bg-transparent p-1" value={discoveryFilters.deadlineDays}
                            onChange={(e) => setDiscoveryFilters((p) => ({ ...p, deadlineDays: e.target.value }))} />
                        </label>
                        {activeCampaign.goal === "Internship" && <label>Max internship weeks{" "}
                          <input type="number" inputMode="numeric" min="1" max="104" step="1"
                            className="w-20 rounded border border-[var(--border)] bg-transparent p-1" value={discoveryFilters.maxWeeks}
                            onChange={(e) => setDiscoveryFilters((p) => ({ ...p, maxWeeks: e.target.value }))} />
                        </label>}
                      </fieldset>
                      <p className="mt-1 text-xs text-[var(--muted)]">Filters apply to your next Discover action. Unknown requirements are not counted as confirmed matches.</p>
                    </details>
                    {providerLeadsAvailable && (
                      <label className="flex items-start gap-2 text-xs text-[var(--muted)]">
                        <input type="checkbox" disabled={busy} checked={includeProviderLeads}
                          onChange={(event) => setIncludeProviderLeads(event.target.checked)} />
                        Include third-party research leads for this search. Uses configured provider quota;
                        these leads cannot be sent applications through Simha unless independently published by the employer.
                      </label>
                    )}
                    {discovery?.saved && (
                      <p className="text-xs text-[var(--muted)]">Showing your last search. Run Discover companies again to refresh these listings.</p>
                    )}
                    {discovery?.message && (
                      <p role="status" className="text-xs text-[var(--muted)]">{discovery.message}</p>
                    )}
                    {!!discovery?.searchDetails && (
                      <p className="text-xs text-[var(--muted)]">
                        {emailListings.length} with application email · {websiteListings.length} website only
                        {Number.isFinite(discovery.searchDetails.compensationResults)
                          && ` · ${discovery.searchDetails.compensationResults} with published compensation`}
                        {discovery.searchDetails.resumeSkillsUsed > 0 && " · Compared against skills from your résumé"}
                      </p>
                    )}
                </>}
                    {step === "Review drafts" && (
<AgentOutreachActions
      headingRef={outreachHeadingRef}
      busy={busy}
      selectionCount={selectedListings.length}
      readyCount={reviewedDrafts.length}
      prepareProgress={prepareProgress}
      previewPending={pendingAction === "Preparing exact preview…"}
      campaignPaused={campaignDeliveryPaused}
      readiness={outreach}
      error={outreachError}
      batchReview={batchReview}
      needsResumeAction={!resumeMeta?.attachmentVersion || needsPacedPdf}
      resumeActionLabel={resumeMeta ? "Replace résumé to continue" : "Upload résumé to continue"}
      onResume={() => focusWorkflow(resumeUploadButtonRef, "Set up")}
      onPrepare={handlePrepareBatch}
      onReview={handleBatchPreview}
      onOpenReview={() => focusWorkflow(exactReviewRef, "Review drafts")}
      onCheckDelivery={deliveryAvailable === false && !campaignDeliveryPaused ? handleCheckBatchStatus : undefined}
      deliveryChecking={pendingAction === "Checking email delivery…"}
      readyChecks={[
        ["Gmail", gmailUsable && gmailEmail ? "Ready" : "Connect Google with Gmail permission"],
        ["Résumé", !resumeMeta?.attachmentVersion ? "Upload the original attachment" : needsPacedPdf ? "Replace with a PDF for auto-send" : "Attachment available"],
        ["Recipients", reviewedDrafts.length ? `${reviewedDrafts.length} selected for review` : "Select eligible drafts with verified application addresses"],
        ["Daily allowance", `${Math.max(0, dailyCap.limit - dailyCap.used)} remaining`],
        ["Queue", deliveryAvailable === true ? "Ready now" : deliveryAvailable === false ? "Paused or unavailable. Check delivery again." : "Not confirmed"],
      ]}
      onSelectDrafts={sendableDrafts.length > 0 && !reviewedDrafts.length && !batchReview
        ? () => focusWorkflow(selectDraftsRef, "Review drafts") : undefined}
    />
)}
                {step === "Discover jobs" && <>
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
                            const key = listingKey(c);
                            const checked = selectedListings.includes(key);
                            const checkKey = openingCheckKey(selected, c.url, listingTitle(c));
                            const blocked = noLongerEligible(openingChecks[checkKey]);
                            return (
                              <article key={`${selected}:${listingKey(c)}`} className="rounded-xl border border-[var(--border)] p-3 text-sm space-y-2">
                                <label className="flex items-center gap-2 font-semibold">
                                  <input type="checkbox" checked={checked}
                                    disabled={busy || !!batchReview || (!checked && (blocked || selectedListings.length >= MAX_EMAIL_BATCH))}
                                    onChange={() => toggleSelection(setSelectedListings, key)} />
                                  <span><strong>{c.name}</strong> · {listingTitle(c) || "Role not published"}</span>
                                </label>
                                <OpeningEvidence opening={c} email />
                                <AgentOpeningCheck campaignId={selected} opening={c}
                                  onResult={(result) => setOpeningChecks((prev) => ({ ...prev, [checkKey]: result }))} />
                                {blocked && <p className="text-xs">This listing is excluded from any new draft or batch selection.</p>}
                              </article>
                            );
                          })}
                        </fieldset>
                      )}
                    </section>
                    {selectedListings.length > 0 && (
                      !resumeMeta?.attachmentVersion ? (
                        <button type="button" className="btn-primary" disabled={busy} onClick={() => focusWorkflow(resumeUploadButtonRef, "Set up")}>
                          {resumeMeta ? "Replace résumé to continue" : "Upload résumé to continue"}
                        </button>
                      ) : (
                        <div className="workflow-prepare">
                          <button type="button" className="btn-primary" disabled={busy || Boolean(outreach.prepareReasons.length)} onClick={handlePrepareBatch}>Prepare drafts ({selectedListings.length})</button>
                          {outreach.prepareReasons.length > 0 && <p role="status">{outreach.prepareReasons.join(" ")}</p>}
                        </div>
                      )
                    )}
                </>}

                {step === "Review drafts" && <>
                    {sendableDrafts.length > 0 && (
                      <section className="space-y-2 rounded-xl border border-[var(--border)] p-4" aria-label="Résumé outreach batch">
                        <h4 className="font-semibold" ref={selectDraftsRef} tabIndex={-1}>Select drafts for batch review</h4>
                        <p className="text-xs text-[var(--muted)]">Save any edits in Draft review first. Select up to {MAX_EMAIL_BATCH}, one draft per recipient. The preview shows the exact messages and attachment.</p>
                        {pacedCampaign && sendableDrafts.some((draft) => !isDraftEligibleForBatch(draft, activeCampaign)) && (
                          <div className="space-y-1 text-sm">
                            <p>Auto-send requires a published skills score of {activeCampaign.min_match_score ?? 50}/100 or higher. To review and send these drafts manually, edit this campaign and choose Draft only. Review the messages again after saving.</p>
                            <button type="button" className="btn-ghost" disabled={busy || batchReview || batchInProgress}
                              onClick={() => startEditCampaign(activeCampaign)}>Edit campaign sending mode</button>
                          </div>
                        )}
                        {sendableDrafts.map((draft) => (
                          <label key={draft._id} className="flex gap-2 items-center text-sm">
                            <input type="checkbox" checked={selectedDrafts.includes(draft._id)}
                              disabled={busy || !!batchReview || (!isCurrentlyEligible(draft) && !selectedDrafts.includes(draft._id))
                                || (!selectedDrafts.includes(draft._id) && (selectedDrafts.length >= MAX_EMAIL_BATCH || selectedRecipients.has(draft.recipient?.toLowerCase())))}
                              onChange={() => toggleSelection(setSelectedDrafts, draft._id)} />
                            <span>
                              {draft.company} · {draft.recipient}
                              {pacedCampaign && (Number.isInteger(draft.matchScore) ? ` · Match ${draft.matchScore}/100` : " · Not enough published skills")}
                              {!isDraftEligibleForBatch(draft, activeCampaign) && " · Not eligible for auto-send"}
                              {noLongerEligible(openingChecks[openingCheckKey(selected, draft.listingUrl, draft.listingTitle)])
                                && " · Not eligible after employer recheck"}
                            </span>
                          </label>
                        ))}
                        <button type="button" className="btn-ghost" onClick={() => focusWorkflow(outreachHeadingRef, "Review drafts")}>Back to email application steps</button>
                      </section>
                    )}

                </>}
                {(step === "Review drafts" || step === "Track applications") && <>
                    {persistedBatch ? (
                      <AgentBatchStatus
                        key={persistedBatch.id}
                        batch={persistedBatch}
                        busy={busy}
                        gmailUsable={gmailUsable}
                        gmailEmail={gmailEmail}
                        attachmentVersion={resumeMeta?.attachmentVersion}
                        uncertain={batchUncertain}
                        capacityChanged={capacityChanged}
                        invalidPreview={invalidPreview}
                        refreshError={batchRefreshError}
                        deliveryAvailable={deliveryAvailable}
                        deliveryNote={outreach.deliveryNote}
                        actionError={outreachError}
                        headingRef={exactReviewRef}
                        onApprove={handleApproveBatch}
                        onRefresh={handleCheckBatchStatus}
                        onCancel={() => handleBatchControl("cancel")}
                        onPause={() => handleBatchControl("pause")}
                        onResume={() => handleBatchControl("resume")}
                        onDownloadResume={handlePreviewResume}
                      />
                    ) : batchRefreshError && (
                      <div className="space-y-2">
                        <p role="alert" className="text-sm">{batchRefreshError}</p>
                        <button type="button" className="btn-ghost" disabled={busy} onClick={handleCheckBatchStatus}>Check saved batches</button>
                      </div>
                    )}
                </>}

                {step === "Discover jobs" && <>
                    {(discovery || websiteApplications.length > 0 || applicationsLoadError) && (
                      <section aria-label="Apply on company site" className="space-y-3">
                        <h4 ref={websiteHeadingRef} tabIndex={-1} className="font-semibold">Apply on company site</h4>
                        <p className="text-xs text-[var(--muted)]">Apply with the employer directly, then mark the listing here to keep track. Simha does not submit website applications.</p>
                        {applicationsLoadError && <p role="alert" className="text-sm">{applicationsLoadError}</p>}
                        {discovery && websiteListings.length === 0 && <p className="text-sm">No website-only listings found for this search.</p>}
                        {websiteListings.length > 0 && (
                          <div id="website-opening-results" className="grid gap-2 sm:grid-cols-2">
                            {visibleWebsiteOpenings(websiteListings, websiteExpanded).map((c) => {
                              const applied = findWebsiteApplication(websiteApplications, c);
                              return <article key={`${selected}:${listingKey(c)}`} className="rounded-xl border border-[var(--border)] p-3 text-sm space-y-2">
                                <h5 className="font-semibold">{c.name}</h5>
                                <p className="font-medium">{listingTitle(c) || "Role not published"}</p>
                                <OpeningEvidence opening={c} />
                                <AgentOpeningCheck campaignId={selected} opening={c} />
                                <AgentPortalPrep opening={c} />
                                <div className="flex flex-wrap gap-3">
                                  <a href={c.url || c.provenanceUrl} target="_blank" rel="noreferrer" className="underline">
                                    {c.trackerUrl ? "Check employer page" : "Apply on employer site"}
                                  </a>
                                  {c.trackerUrl && <a href={c.trackerUrl} target="_blank" rel="noreferrer" className="underline">Tracker source</a>}
                                </div>
                                {applied ? <p className="font-medium">Applied</p> : (
                                  <button type="button" className="btn-ghost" disabled={busy || loadedApplicationsCampaign !== selected || Boolean(applicationsLoadError)} onClick={() => handleMarkApplied(c)}>
                                    Mark applied
                                  </button>
                                )}
                              </article>;
                            })}
                          </div>
                        )}
                        {websiteListings.length > 5 && (
                          <div className="flex flex-wrap items-center gap-2">
                            <p className="text-xs text-[var(--muted)]" role="status">
                              Showing {visibleWebsiteOpenings(websiteListings, websiteExpanded).length} of {websiteListings.length} website openings.
                            </p>
                            <button type="button" className="btn-ghost" aria-controls="website-opening-results" aria-expanded={websiteExpanded}
                              onClick={() => {
                                setWebsiteExpanded(!websiteExpanded);
                                if (websiteExpanded) focusWorkflow(websiteHeadingRef);
                              }}>
                              {websiteExpanded ? "Show less" : "Show more"}
                            </button>
                          </div>
                        )}
                        {websiteApplications.length > 0 && (
                          <section aria-label="Website applications marked applied" className="space-y-2">
                            <h5 className="font-semibold">Marked applied</h5>
                            {websiteApplications.map((app) => (
                              <article key={app._id} className="rounded border border-[var(--border)] p-3 flex flex-wrap items-center justify-between gap-2 text-sm">
                                <div className="min-w-0 break-words">
                                  <a href={app.url} target="_blank" rel="noreferrer" className="underline font-medium">{app.name}</a>
                                  {app.title && <p>{app.title}</p>}
                                  {app.location && <p>{app.location}</p>}
                                  {app.appliedAt && <p>Marked {new Date(parseAgentTimestamp(app.appliedAt)).toLocaleDateString()}</p>}
                                </div>
                                <button type="button" className="btn-ghost" disabled={busy} onClick={() => handleUndoApplied(app)}>Undo</button>
                              </article>
                            ))}
                          </section>
                        )}
                      </section>
                    )}
                </>}

                {step === "Review drafts" && <>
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
                            {draft.draftSource === "verified_listing_template" && (
                              <p className="text-xs text-[var(--muted)]">
                                Initial draft based on the verified listing and the active résumé.
                                {draft.draftEvidenceSkills?.length ? ` Skills cited: ${draft.draftEvidenceSkills.join(", ")}.`
                                  : " No skill claims were added without evidence."}
                              </p>
                            )}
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

                          {draft.status === "Drafted" && <AgentPortfolioButton disabled={busy || Boolean(batchReview)} />}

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
                                  Approve draft (does not send)
                                </button>
                                <button className="btn-ghost" disabled={busy || !!batchReview} value="skip">
                                  Skip
                                </button>
                              </>
                            )}
                            {draft.publishedApplication && sendableDrafts.some((item) => item._id === draft._id) && !batchReview && (
                              <button type="button" className="btn-ghost" disabled={busy}
                                onClick={() => focusWorkflow(selectDraftsRef, "Review drafts")}>Go to email review &amp; send</button>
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
                </>}

                {step === "Track applications" && <>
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
                </>}
                  </section>
                )}

                {step === "Track applications" && <>
                {/* 4. Calendar Event Creation with Mandatory Review */}
                <details><summary>Interview and follow-up tools</summary><section id="job-interviews" className="scroll-mt-4 rounded-2xl border border-[var(--border)] p-4 space-y-3">
                  <h2 className="text-xl font-semibold">Schedule interview / follow-up (Google Calendar)</h2>
                  <AgentInterviewInvite disabled={busy || Boolean(calendarReview)}
                    onPrefill={(timing) => setCalendarForm((prev) => ({ ...prev, title: prev.title || "Interview", ...timing }))} />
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

                <div id="job-resume-tools" className="scroll-mt-4">
                  <AgentResumeTools campaignId={selected} openings={discovery?.companies ?? []}
                    activeResumeKey={resumeMeta?.attachmentVersion || resumeMeta?.id || ""}
                    activeResumeVersion={resumeMeta?.attachmentVersion ?? null} workspaceBusy={busy}
                    onActiveResumeChanged={applyActivatedResume} />
                </div>
                </details><div id="job-application-tracker" className="scroll-mt-4">
                  <AgentApplicationTracker campaigns={campaigns} onReviewCampaign={(id) => { selectCampaign(id); setChosenStep("Review drafts"); }} />
                </div>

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
                </>}
              </>
            )}
          </>
        )}
      </div>
    </main>
  );
}
