import assert from "node:assert/strict";
import test from "node:test";
import { outreachReadiness, visibleWebsiteOpenings } from "../src/services/agentOutreachWorkflow.js";

const workable = {
  selectionCount: 2, readyCount: 2, preparedCount: 2, hasResumeVersion: true, gmailUsable: true,
  senderEmail: "fake@example.test", capacity: { remaining: 8 },
};

test("a résumé with extracted text but no original file cannot prepare or preview selected applications", () => {
  const result = outreachReadiness({ ...workable, hasResumeVersion: false, readyCount: 0, preparedCount: 0 });
  assert.match(result.prepareReasons.join(" "), /Upload or replace/);
  assert.match(result.previewReasons.join(" "), /original file/);
});

test("the paused worker and exhausted limits are shown without blocking creation of an exact preview", () => {
  for (const options of [
    { deliveryAvailable: false, deliveryReason: "Delivery paused" },
    { capacity: { remaining: 0 } },
  ]) {
    const result = outreachReadiness({ ...workable, ...options });
    assert.deepEqual(result.previewReasons, []);
    assert.match(result.deliveryNote, /paused|No email capacity/);
  }
});

test("a missing sender and unscored drafts have actionable messages", () => {
  const result = outreachReadiness({ ...workable, senderEmail: "", readyCount: 0 });
  assert.match(result.previewReasons.join(" "), /Reconnect Google/);
  assert.match(result.previewReasons.join(" "), /eligible prepared draft/);
});

test("website jobs start at five and disclosure can reveal all or collapse again", () => {
  const results = [1, 2, 3, 4, 5, 6, 7];
  assert.deepEqual(visibleWebsiteOpenings(results, false), [1, 2, 3, 4, 5]);
  assert.deepEqual(visibleWebsiteOpenings(results, true), results);
  assert.deepEqual(visibleWebsiteOpenings(results, false), [1, 2, 3, 4, 5]);
  assert.deepEqual(visibleWebsiteOpenings([1, 2], false), [1, 2]);
});
