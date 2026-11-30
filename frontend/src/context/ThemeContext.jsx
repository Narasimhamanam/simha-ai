import { useState, useEffect, useSyncExternalStore } from "react";

import { ThemeContext } from "./useTheme";

function subscribe(listener) {
  const media = window.matchMedia("(prefers-color-scheme: dark)");
  media.addEventListener("change", listener);
  return () => media.removeEventListener("change", listener);
}
const systemDark = () => window.matchMedia("(prefers-color-scheme: dark)").matches;

function resolveInitialTheme() {
  try {
    const stored = localStorage.getItem("simha-theme") || localStorage.getItem("astra-theme");
    if (stored === "light" || stored === "dark" || stored === "system") return stored;
  } catch { /* Storage can be disabled by browser settings. */ }
  return "system";
}

function applyTheme(preference) {
  const root = document.documentElement;
  let effective = preference;
  if (preference === "system") {
    effective = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  if (effective === "dark") {
    root.classList.add("dark");
    root.classList.remove("light");
  } else {
    root.classList.add("light");
    root.classList.remove("dark");
  }
  return effective;
}

export function ThemeProvider({ children }) {
  const [preference, setPreference] = useState(resolveInitialTheme);
  const dark = useSyncExternalStore(subscribe, systemDark);
  const effective = preference === "system" ? (dark ? "dark" : "light") : preference;
  useEffect(() => {
    applyTheme(effective);
    try { localStorage.setItem("simha-theme", preference); }
    catch { /* Apply the theme even if storage is disabled. */ }
  }, [effective, preference]);

  const value = {
    preference,
    theme: effective,
    setTheme: setPreference,
    toggleTheme: () => setPreference((p) => p === "dark" ? "light" : p === "light" ? "system" : "dark"),
  };

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

