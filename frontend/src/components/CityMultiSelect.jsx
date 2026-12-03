import { useEffect, useId, useRef, useState } from "react";
import indianCities from "../data/indianCities.json";
import { CITY_LIMIT, filterCities, toggleCity } from "../data/cityPicker";

export default function CityMultiSelect({ value, onChange, error = "" }) {
  const [query, setQuery] = useState("");
  const id = useId();
  const detailsRef = useRef(null);
  const summaryRef = useRef(null);
  const searchRef = useRef(null);
  const cities = filterCities(indianCities, query);
  const full = value.length >= CITY_LIMIT;

  useEffect(() => {
    if (error && detailsRef.current) {
      detailsRef.current.open = true;
      searchRef.current?.focus();
    }
  }, [error]);

  function handleToggle(event) {
    if (event.currentTarget.open) searchRef.current?.focus();
    else setQuery("");
  }

  function handleKeyDown(event) {
    if (event.key === "Escape" && detailsRef.current?.open) {
      event.preventDefault();
      detailsRef.current.open = false;
      summaryRef.current?.focus();
    }
  }

  return (
    <fieldset className="min-w-0 space-y-2">
      <legend className="text-sm font-medium">Locations</legend>
      <p id={id + "-help"} className="text-xs text-[var(--muted)]">
        Select 1 to {CITY_LIMIT} Indian cities.
      </p>
      {value.length > 0 && (
        <ul className="flex flex-wrap gap-2" aria-label="Selected cities">
          {value.map((city) => (
            <li key={city}>
              <input type="hidden" name="locations" value={city} />
              <button
                type="button"
                aria-label={`Remove ${city}`}
                className="rounded-full border border-[var(--border)] px-3 py-1 text-sm"
                onClick={() => {
                  summaryRef.current?.focus();
                  onChange(toggleCity(value, city, indianCities));
                }}
              >
                {city} <span aria-hidden="true">×</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <details
        ref={detailsRef}
        className="rounded border border-[var(--border)]"
        onToggle={handleToggle}
        onKeyDown={handleKeyDown}
      >
        <summary
          ref={summaryRef}
          className="cursor-pointer p-2 text-sm"
          aria-describedby={error ? `${id}-help ${id}-error` : id + "-help"}
        >
          Choose Indian cities ({value.length}/{CITY_LIMIT} selected)
        </summary>
        <div className="space-y-2 border-t border-[var(--border)] p-2">
          <label className="block text-sm" htmlFor={id + "-search"}>Search cities</label>
          <input
            id={id + "-search"}
            ref={searchRef}
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") event.preventDefault();
            }}
            placeholder="e.g. Guntur, Hyderabad, Bengaluru"
            autoComplete="off"
            aria-describedby={error ? id + "-error" : undefined}
            className="w-full rounded border border-[var(--border)] bg-transparent p-2 text-sm"
          />
          <p className="text-xs text-[var(--muted)]" role="status">
            {full && `Maximum of ${CITY_LIMIT} selected. Remove a city to add another. `}
            {cities.length ? `${cities.length} cities available.` : "No cities match your search."}
          </p>
          <ul className="max-h-52 overflow-auto" aria-label="City options">
            {cities.map((city) => {
              const checked = value.includes(city);
              return (
                <li key={city}>
                  <label className="flex items-center gap-2 rounded px-2 py-1.5 text-sm focus-within:ring-1 focus-within:ring-inset">
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={full && !checked}
                      onChange={() => onChange(toggleCity(value, city, indianCities))}
                    />
                    {city}
                  </label>
                </li>
              );
            })}
          </ul>
        </div>
      </details>
      {error && <p id={id + "-error"} className="text-sm" role="alert">{error}</p>}
    </fieldset>
  );
}
