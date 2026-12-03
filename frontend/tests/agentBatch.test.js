import assert from "node:assert/strict";
import test from "node:test";
import { DRAFT_PREPARE_CONCURRENCY, MAX_EMAIL_BATCH, isDraftEligibleForBatch, prepareBatch, splitDiscoveryResults, toggleBatchSelection } from "../src/services/agentBatch.js";

test("email tab has only published emails; website leads cannot be selected for email", () => {
  const email = { url: "https://example.com/1", contacts: [{ email: "jobs@example.com" }] };
  const website = { url: "https://example.com/2", contacts: [] };
  const tracker = { url: "https://example.com/3", trackerUrl: "https://tracker.test/3", contacts: [{ email: "stale@example.com" }] };
  const missing = { url: "https://example.com/4", contacts: [{}] };
  assert.deepEqual(splitDiscoveryResults([email, tracker, website, missing]), { email: [email], website: [tracker, website, missing] });
  assert.deepEqual(splitDiscoveryResults(undefined), { email: [], website: [] });
});

test("batch accepts exactly 20 unique selections and permits removal at the limit", () => {
  const keys = Array.from({ length: MAX_EMAIL_BATCH + 1 }, (_, index) => `listing-${index}`);
  const selected = keys.reduce(toggleBatchSelection, []);
  assert.equal(MAX_EMAIL_BATCH, 20);
  assert.deepEqual(selected, keys.slice(0, 20));
  const removed = toggleBatchSelection(selected, keys[0]);
  assert.deepEqual(toggleBatchSelection(removed, keys[20]), keys.slice(1));
});

test("prepares all 20 with bounded concurrency, ordered outcomes and progress even if one fails", async () => {
  let inFlight = 0;
  let peak = 0;
  const progress = [];
  const results = await prepareBatch(Array.from({ length: 20 }, (_, index) => index), async (index) => {
    inFlight += 1;
    peak = Math.max(peak, inFlight);
    await new Promise((resolve) => setTimeout(resolve, (index % 3) + 1));
    inFlight -= 1;
    if (index === 7) throw new Error("Source no longer lists the email");
    return index;
  }, (done, total) => progress.push([done, total]));
  assert.equal(peak, DRAFT_PREPARE_CONCURRENCY);
  assert.equal(results[7].status, "rejected");
  assert.equal(results[7].reason.message, "Source no longer lists the email");
  assert.deepEqual(results.map((r) => r.value), Array.from({ length: 20 }, (_, index) => index !== 7 ? index : undefined));
  assert.deepEqual(progress, Array.from({ length: 20 }, (_, index) => [index + 1, 20]));
});

test("paced batches accept only scored direct-email drafts at or above campaign minimum", () => {
  const campaign = { outreach_mode: "auto_send", min_match_score: 65 };
  assert.equal(isDraftEligibleForBatch({ outreachChannel: "direct_email", matchScore: 65 }, campaign), true);
  assert.equal(isDraftEligibleForBatch({ outreachChannel: "direct_email", matchScore: 64 }, campaign), false);
  assert.equal(isDraftEligibleForBatch({ outreachChannel: "direct_email", matchScore: null }, campaign), false);
  assert.equal(isDraftEligibleForBatch({ outreachChannel: "portal_only", matchScore: 100 }, campaign), false);
  assert.equal(isDraftEligibleForBatch({}, { outreach_mode: "draft_only" }), true);
});
