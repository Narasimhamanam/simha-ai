const MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split(" ");
const ZONES = { IST: "Asia/Kolkata", UTC: "UTC", GMT: "UTC" };
const two = value => String(value).padStart(2, "0");

export function parseInterviewInvite(text) {
  if (typeof text !== "string" || text.length > 6000) return null;
  const iso = [...text.matchAll(/\b(20\d{2})-(\d{2})-(\d{2})\b/g)]
    .map(x => [Number(x[1]), Number(x[2]), Number(x[3])]);
  const written = [...text.matchAll(/\b(\d{1,2})\s+(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(20\d{2})\b/gi)]
    .map(x => [Number(x[3]), MONTHS.indexOf(x[2].slice(0, 3).toLowerCase()) + 1, Number(x[1])]);
  const [d] = [...iso, ...written];
  if (!d || new Set([...iso, ...written].map(x => x.join("-"))).size !== 1) return null;

  const [y, m, day] = d;
  const date = new Date(Date.UTC(y, m - 1, day));
  if (date.getUTCMonth() + 1 !== m || date.getUTCDate() !== day) return null;
  const dates = `${y}-${two(m)}-${two(day)}`;

  const times = [...text.matchAll(/\b(\d{1,2}):(\d{2})\s*(AM|PM)?\s*(?:[-–—]|\bto\b)\s*(\d{1,2}):(\d{2})(?:\s*(AM|PM))?\b/gi)];
  if (times.length !== 1) return null;
  const [, h1, m1, p1, h2, m2, p2] = times[0];
  if (Boolean(p1) !== Boolean(p2)) return null;
  const minutes = (h, min, period) => {
    h = Number(h); min = Number(min);
    if (min > 59 || (period ? h < 1 || h > 12 : h > 23)) return NaN;
    return (period ? h % 12 + (period.toUpperCase() === "PM" ? 12 : 0) : h) * 60 + min;
  };
  const a = minutes(h1, m1, p1), b = minutes(h2, m2, p2);
  if (!(b > a)) return null;
  const zones = [...text.matchAll(/\b(?:[A-Za-z]+(?:_[A-Za-z]+)*\/[A-Za-z_]+(?:\/[A-Za-z_]+)*|IST|UTC|GMT)\b/g)]
    .map(x => ZONES[x[0]] || x[0]).filter(zone => {
      try { return Boolean(new Intl.DateTimeFormat("en", { timeZone: zone })); } catch { return false; }
    });
  if (new Set(zones).size !== 1) return null;
  const time = value => `${dates}T${two(Math.floor(value / 60))}:${two(value % 60)}`;
  return { start: time(a), end: time(b), timezone: zones[0] };
}
