import assert from "node:assert/strict";
import test from "node:test";
import { googleCallbackProvider, normalizeGoogleStatus } from "../src/services/googleConnectionState.js";

test("Google v2 state routes callbacks through the existing registered Gmail redirect; old requests stay on legacy routes", () => {
  assert.equal(googleCallbackProvider("gmail", "google-v2.abc"), "google");
  assert.equal(googleCallbackProvider("calendar", "old-state"), "calendar");
  assert.equal(googleCallbackProvider("gmail", "old-state"), "gmail");
  assert.equal(googleCallbackProvider("google", null), "google");
  assert.equal(googleCallbackProvider("unknown", "google-v2.abc"), null);
});

test("legacy Gmail is still connected without pretending Calendar is enabled", () => {
  assert.deepEqual(normalizeGoogleStatus({ gmailConnected: true, legacy: true, email: "user@example.test" }), {
    connected: true, gmailConnected: true, calendarConnected: false, legacy: true, email: "user@example.test",
  });
  assert.equal(normalizeGoogleStatus({ connected: false }).connected, false);
});
