export const PAGE_PATHS = Object.freeze({
  chat: "/",
  agent: "/agent",
  email: "/email",
  calendar: "/calendar",
  url: "/url",
  documents: "/documents",
  history: "/history",
  settings: "/settings",
  pricing: "/pricing",
  payment_status: "/payment/status",
  legal: "/legal",
  admin: "/admin",
});

const PATH_TO_PAGE = new Map(Object.entries(PAGE_PATHS).map(([page, path]) => [path, page]));
PATH_TO_PAGE.set("/privacy", "legal");
PATH_TO_PAGE.set("/terms", "legal");

export function resolveLegalTab(pathname = "") {
  return pathname.replace(/\/+$/, "") === "/privacy" ? "privacy" : "terms";
}

export function resolvePageFromLocation({ pathname, search }) {
  const path = pathname.replace(/\/+$/, "") || "/";
  const params = new URLSearchParams(search);
  if (path === "/payment/status" || path === "/payment/success"
      || params.has("order_id") || params.has("link_id")) {
    return "payment_status";
  }
  if (["google", "gmail", "calendar"].includes(params.get("oauth"))) return "agent";
  return PATH_TO_PAGE.get(path) ?? "chat";
}
