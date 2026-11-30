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
  return "dark";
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
  const [palette,setPalette] = useState(() => document.documentElement.dataset.theme || "savanna");
  const dark = useSyncExternalStore(subscribe, systemDark);
  const effective = preference === "system" ? (dark ? "dark" : "light") : preference;
  useEffect(() => {
    applyTheme(effective);
    document.documentElement.dataset.mode = effective;
    document.documentElement.dataset.theme = palette;
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", getComputedStyle(document.documentElement).getPropertyValue("--bg-rgb").trim().replace(/^(.*)$/, "rgb($1)"));
    try { localStorage.setItem("simha-theme", preference); localStorage.setItem("simha-palette", palette); }
    catch { /* Apply the theme even if storage is disabled. */ }
  }, [effective, preference, palette]);

  const value = {
    palette, setPalette, preference,
    theme: effective,
    setTheme: setPreference,
    toggleTheme: () => setPreference((p) => p === "dark" ? "light" : p === "light" ? "system" : "dark"),
  };

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

