import { BACKEND_URL } from "./backendUrl.js";

const PING_INTERVAL_MS = 4 * 60 * 1000;

let intervalId = null;

export function startKeepAlive() {
  if (intervalId) return; // already running

  const ping = async () => {
    try {
      await fetch(`${BACKEND_URL}/ping`, { method: "GET" });
    } catch {
      // Silently ignore — server might be momentarily unavailable
    }
  };

  // Ping once immediately on start
  ping();

  // Then keep pinging every 8 minutes
  intervalId = setInterval(ping, PING_INTERVAL_MS);
}

export function stopKeepAlive() {
  if (intervalId) {
    clearInterval(intervalId);
    intervalId = null;
  }
}
