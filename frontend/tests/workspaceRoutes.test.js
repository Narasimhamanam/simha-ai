import assert from "node:assert/strict";
import test from "node:test";
import { PAGE_PATHS, resolveLegalTab, resolvePageFromLocation } from "../src/services/workspaceRoutes.js";

const resolve = (pathname, search = "") => resolvePageFromLocation({ pathname, search });

test("each configured workspace link opens its own view", () => {
  for (const [page, path] of Object.entries(PAGE_PATHS)) assert.equal(resolve(path), page);
  assert.equal(resolve("/pricing/"), "pricing");
});

test("recognizes both OAuth callbacks and legacy payment returns", () => {
  assert.equal(resolve("/", "?oauth=gmail&code=test"), "agent");
  assert.equal(resolve("/", "?oauth=google&code=test"), "agent");
  assert.equal(resolve("/", "?oauth=calendar&error=access_denied"), "agent");
  assert.equal(resolve("/payment/success"), "payment_status");
  assert.equal(resolve("/", "?link_id=test"), "payment_status");
  assert.equal(resolve("/", "?order_id=test"), "payment_status");
});

test("unrelated query values and path prefixes do not open callback pages", () => {
  assert.equal(resolve("/pricing", "?next=order_id"), "pricing");
  assert.equal(resolve("/", "?next=oauth=gmail"), "chat");
  assert.equal(resolve("/payment/status-extra"), "chat");
});


test("public policy URLs resolve directly without requiring navigation from a signed-in view", () => {
  assert.equal(resolve("/privacy"), "legal");
  assert.equal(resolve("/terms"), "legal");
  assert.equal(resolveLegalTab("/privacy/"), "privacy");
  assert.equal(resolveLegalTab("/terms"), "terms");
});
