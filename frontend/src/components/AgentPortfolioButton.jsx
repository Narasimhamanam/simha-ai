import { useEffect, useRef, useState } from "react";
import API from "../services/api";
import { appendPortfolio } from "../services/agentPortfolio";

export default function AgentPortfolioButton({ disabled }) {
  const request = useRef(null);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState("");

  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    if (disabled) request.current?.abort();
  }, [disabled]);

  async function insert(event) {
    const button = event.currentTarget;
    const body = button.form?.elements.namedItem("body");
    if (request.current || !body || body.readOnly) return;
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setNotice("");
    try {
      const { data } = await API.get("/api/agent/job-preferences", { signal: controller.signal, skipRetry: true });
      if (controller.signal.aborted || !body.isConnected || button.form?.elements.namedItem("body") !== body || body.readOnly) return;
      const result = appendPortfolio(body.value, data?.profile?.portfolioUrl, body.maxLength);
      if (result.text !== undefined) body.value = result.text;
      setNotice(result.message);
    } catch {
      if (!controller.signal.aborted) setNotice("Could not load your saved portfolio link. Try again.");
    } finally {
      request.current = null;
      if (button.isConnected) setLoading(false);
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <button type="button" className="btn-ghost !py-1 !px-2" disabled={disabled || loading}
        aria-busy={loading} onClick={insert}>
        {loading ? "Loading saved portfolio…" : "Insert saved portfolio link"}
      </button>
      <span role="status">{notice}</span>
    </div>
  );
}
