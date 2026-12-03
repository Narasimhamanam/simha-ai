export default function AgentActionText({ active = false, children }) {
  return (
    <span className="inline-flex items-center gap-2">
      {active && (
        <span
          aria-hidden="true"
          className="inline-block size-4 shrink-0 rounded-full border-2 border-current border-r-transparent motion-safe:animate-spin"
        />
      )}
      {children}
    </span>
  );
}
