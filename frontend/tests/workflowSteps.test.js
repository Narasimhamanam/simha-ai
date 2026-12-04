import test from "node:test";
import assert from "node:assert/strict";
import { resumeWorkflow } from "../src/services/workflowSteps.js";

const empty = { queue: [], drafts: [] };
for (const [data, expected] of [
  [empty, "Set up"],
  [{ ...empty, selected: {}, resumeReady: true, connected: true }, "Discover jobs"],
  [{ ...empty, drafts: [{}] }, "Review drafts"],
  [{ ...empty, queue: [{}], batch: { status: "previewed" } }, "Review drafts"],
  [{ ...empty, batch: { status: "approved" } }, "Track applications"],
]) {
  test("Resume saved workspace at " + expected, () => assert.equal(resumeWorkflow(data), expected));
}
