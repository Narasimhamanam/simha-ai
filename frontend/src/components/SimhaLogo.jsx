export default function SimhaLogo({ size = "md", showWordmark = true, showTagline = true, className = "" }) {
  const pixels = { xs: 20, sm: 30, md: 36, lg: 42, xl: 54 }[size] || 36;
  return (
    <span className={`inline-flex items-center gap-2.5 ${className}`}>
      <img src="/favicon.svg" width={pixels} height={pixels} alt={showWordmark ? "" : "Simha AI"} />
      {showWordmark && <span><strong className="tracking-tight">Simha AI</strong>{showTagline && <small className="block text-[var(--muted)]">Multi-agent workspace</small>}</span>}
    </span>
  );
}
