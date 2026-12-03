export const BACKEND_URL = (
  import.meta.env.VITE_SIMHA_API_ORIGIN?.trim() ||
  import.meta.env.VITE_BACKEND_URL?.trim() ||
  "https://simha-ai-backend.onrender.com"
).replace(/\/+$/, "");
