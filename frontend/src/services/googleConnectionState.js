export function googleCallbackProvider(kind, state) {
  if (kind === "google") return "google";
  if (!["gmail", "calendar"].includes(kind)) return null;
  return typeof state === "string" && state.startsWith("google-v2.") ? "google" : kind;
}

export function normalizeGoogleStatus(data = {}) {
  const gmailConnected = data.gmailConnected === true;
  const calendarConnected = data.calendarConnected === true;
  return {
    connected: data.connected === true || gmailConnected || calendarConnected,
    gmailConnected, calendarConnected,
    email: typeof data.email === "string" ? data.email : "",
    legacy: data.legacy === true,
  };
}
