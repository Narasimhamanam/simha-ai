import assert from "node:assert/strict";
import test from "node:test";
import {
  canApprovePreview, findWebsiteApplication, isBatchInProgress, listingKey, mostRelevantBatch,
  normalizeWebsiteApplications, parseAgentTimestamp,
} from "../src/services/persistedAgentBatches.js";

const verified = { gmailUsable: true, gmailEmail: "owner@test.invalid", attachmentVersion: "resume-1", now: Date.parse("2026-12-03T10:00:00Z") };
const preview = { id: "stored-batch", status: "previewed", previewHash: "payload", items: [{ draftId: "a" }],
  senderEmail: "owner@test.invalid", resumeVersion: "resume-1", expiresAt: "2026-12-03T10:05:00" };

test("only nonempty unexpired exact-sender and exact-résumé previews can be approved", () => {
  assert.equal(canApprovePreview(preview, verified), true);
  assert.equal(canApprovePreview({ ...preview, expiresAt: "2026-12-03T09:55:00Z" }, verified), false);
  assert.equal(canApprovePreview({ ...preview, items: [] }, verified), false);
  assert.equal(canApprovePreview({ ...preview, previewHash: undefined }, verified), false);
  assert.equal(canApprovePreview({ ...preview, status: "approved" }, verified), false);
  assert.equal(canApprovePreview(preview, { ...verified, gmailEmail: "other@test.invalid" }), false);
  assert.equal(canApprovePreview(preview, { ...verified, gmailUsable: false }), false);
  assert.equal(canApprovePreview(preview, { ...verified, attachmentVersion: "resume-2" }), false);
  assert.equal(canApprovePreview(preview, { ...verified, uncertain: true }), false);
});

test("non-offset server timestamps are UTC", () => {
  assert.equal(parseAgentTimestamp("2026-12-03T10:30:00"), parseAgentTimestamp("2026-12-03T10:30:00Z"));
  assert.equal(parseAgentTimestamp("2026-12-03T16:00:00+05:30"), parseAgentTimestamp("2026-12-03T10:30:00Z"));
});

test("recovery prioritizes active batches over most recent finished entries", () => {
  const complete = { id:"v1", status:"completed" };
  const active = { id:"v2", status:"approved" };
  assert.equal(isBatchInProgress({ status:"recovering" }), true);
  assert.equal(mostRelevantBatch([complete, active]), active);
  assert.equal(mostRelevantBatch([complete]), complete);
  assert.equal(mostRelevantBatch([]), null);
});

test("job titles distinguish listings and records at the same website URL", () => {
  const first = { url:"https://company.test/jobs", title:"Developer" };
  const other = { ...first, title:"Designer" };
  assert.notEqual(listingKey(first), listingKey(other));
  const data = [{ ...first, _id:"marked" }];
  assert.equal(findWebsiteApplication(data, first), data[0]);
  assert.equal(findWebsiteApplication(data, other), undefined);
  assert.deepEqual(normalizeWebsiteApplications(data), data);
});

test("a paused approval stays active and prevents opening another sending batch", () => {
  const paused = { id: "paused", status: "paused" };
  const completed = { id: "latest", status: "completed" };
  assert.equal(mostRelevantBatch([completed, paused]), paused);
});
