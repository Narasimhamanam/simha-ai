import { useState } from "react";
import API from "../services/api";
import { listingTitle } from "../services/persistedAgentBatches";

const statuses = {
  listed: "Found on the employer’s source.",
  not_listed: "The employer’s source did not list this opening. Check directly before applying.",
  source_unavailable: "The employer’s source could not be reached. This does not mean the role is closed.",
  unverified: "Simha could not verify this exact opening. Check the employer’s page yourself.",
};
const contactStatuses = {
  published: "The employer still publishes this application address.",
  not_published: "The current source did not confirm this application address.",
  unverified: "The application address could not be verified.",
};

export default function AgentOpeningCheck({ campaignId, opening, onResult }) {
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState(null);
  async function recheck() {
    if (checking || !opening?.url) return;
    setChecking(true);
    try {
      const { data } = await API.post(`/api/agent/campaigns/${campaignId}/openings/recheck`,
        { url: opening.url, listingTitle: listingTitle(opening) || undefined }, { timeout: 15000, skipRetry: true });
      setResult(data);
      onResult?.(data);
    } catch {
      setResult({ status: "source_unavailable" });
    } finally {
      setChecking(false);
    }
  }
  const checked = result?.checkedAt ? new Date(result.checkedAt) : null;
  return (
    <div className="space-y-1">
      <button type="button" className="btn-ghost" disabled={checking || !opening?.url} onClick={recheck}>
        {checking ? "Checking employer source…" : "Recheck this opening"}
      </button>
      {result && <p className="text-xs" role="status">
        {statuses[result.status] || statuses.unverified} {contactStatuses[result.contactStatus] || ""}
        {checked && !Number.isNaN(checked.valueOf()) && ` Checked ${checked.toLocaleString()}.`}
      </p>}
    </div>
  );
}
