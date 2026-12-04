export const steps = ["Set up", "Discover jobs", "Review drafts", "Track applications"];

export function resumeWorkflow({ selected, resumeReady, connected, queue, drafts, batch }) {
  if (batch?.status === "previewed") return "Review drafts";
  if (batch || queue.length) return "Track applications";
  if (drafts.length) return "Review drafts";
  if (selected && resumeReady && connected) return "Discover jobs";
  return "Set up";
}
