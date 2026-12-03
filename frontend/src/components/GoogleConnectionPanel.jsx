import { useEffect, useRef, useState } from "react";
import AgentActionText from "./AgentActionText";
import API from "../services/api";
import { normalizeGoogleStatus } from "../services/googleConnectionState";

export default function GoogleConnectionPanel({
  status, available = true, disabled = false, progress = "", onConnect, onDisconnect, children,
}) {
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);
  const buttonText = status?.connected ? "Reconnect to Google" : "Connect Google";
  const connecting = progress === "Connecting Google…";
  const disconnecting = progress === "Disconnecting Google…";
  const incomplete = !status?.gmailConnected || !status?.calendarConnected;
  return (
    <section aria-label="Google connection" className="rounded-2xl border border-[var(--border)] p-4 space-y-3">
      <h2 className="text-lg font-semibold">Google connection</h2>
      <p className="text-xs text-[var(--muted)]">Connect once to send approved emails with Gmail and create approved events in Google Calendar.</p>
      {!available && <p className="text-sm">Google is unavailable right now. Drafting still works.</p>}
      {status && (
        <>
          <p className="text-sm break-words" role="status">
            {status.connected ? `Connected${status.email ? ` as ${status.email}` : ""}` : "Not connected"}
          </p>
          <p className="text-xs text-[var(--muted)]">
            Gmail: {status.gmailConnected ? "Ready" : "Not connected"} · Calendar: {status.calendarConnected ? "Ready" : "Not connected"}
          </p>
          {status.legacy && <p className="text-xs">Your existing connection still works for its enabled services. Reconnect once to give Gmail and Calendar access from the same account.</p>}
        </>
      )}
      <div className="flex flex-wrap gap-2">
        {(!status?.connected || status.legacy || incomplete) && (
          <button type="button" className="btn-primary" disabled={disabled || !available} aria-busy={connecting} onClick={onConnect}>
            <AgentActionText active={connecting}>{connecting ? progress : buttonText}</AgentActionText>
          </button>
        )}
        {status?.connected && !confirmDisconnect && (
          <button type="button" className="btn-ghost" disabled={disabled} onClick={() => setConfirmDisconnect(true)}>Disconnect Google</button>
        )}
      </div>
      {status?.connected && confirmDisconnect && (
        <section aria-label="Confirm Google disconnect" className="space-y-2">
          <p className="text-sm">Disconnect both Gmail and Calendar from Agent Mode? This won’t sign you out of Simha.</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn-ghost" disabled={disabled} onClick={() => setConfirmDisconnect(false)}>Keep connection</button>
            <button type="button" className="btn-ghost" disabled={disabled} aria-busy={disconnecting} onClick={onDisconnect}>
              <AgentActionText active={disconnecting}>{disconnecting ? progress : "Confirm disconnect"}</AgentActionText>
            </button>
          </div>
        </section>
      )}
      {children}
    </section>
  );
}

export function SettingsGoogleConnection() {
  const [status, setStatus] = useState(null);
  const [progress, setProgress] = useState("");
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const lock = useRef(false);

  useEffect(() => {
    const controller = new AbortController();
    API.get("/api/agent/google/status", { signal: controller.signal, skipRetry: true }).then(({ data }) => {
      if (!controller.signal.aborted) setStatus(normalizeGoogleStatus(data));
    }).catch(() => {
      if (!controller.signal.aborted) setError("Could not check the Google connection.");
    });
    return () => controller.abort();
  }, [attempt]);

  async function update(action) {
    if (lock.current) return;
    lock.current = true;
    setError("");
    setProgress(action === "connect" ? "Connecting Google…" : "Disconnecting Google…");
    try {
      const { data } = await API.post(`/api/agent/google/${action}`, undefined, { skipRetry: true });
      if (data.authUrl) {
        window.location.assign(data.authUrl);
        return;
      }
      setStatus(normalizeGoogleStatus(data));
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "Google connection could not be updated. Try again.");
    } finally {
      lock.current = false;
      setProgress("");
    }
  }

  return <GoogleConnectionPanel
    key={String(status?.connected)}
    status={status}
    disabled={Boolean(progress) || !status}
    progress={progress}
    onConnect={() => update("connect")}
    onDisconnect={() => update("disconnect")}
  >
    {!status && !error && <p role="status"><AgentActionText active>Checking Google connection…</AgentActionText></p>}
    {error && (
      <div className="space-y-2">
        <p role="alert" className="text-sm">{error}</p>
        {!status && <button type="button" className="btn-ghost" onClick={() => { setError(""); setAttempt((value) => value + 1); }}>Check again</button>}
      </div>
    )}
  </GoogleConnectionPanel>;
}
