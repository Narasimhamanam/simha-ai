import test from "node:test";
import assert from "node:assert/strict";
import { makePortalAnswer } from "../src/services/portalPrep.js";

test("portal draft is limited to the opening and the candidate’s facts", () => {
  assert.equal(makePortalAnswer({ company: " Acme ", role: "Engineer", interest: "I like testing APIs.", evidence: "I wrote one integration test." }),
    "I am interested in the Engineer role at Acme.\n\nI like testing APIs.\n\nI wrote one integration test.");
  assert.equal(makePortalAnswer({ company: "Acme", role: "Engineer", interest: "Interested." }), "");
  assert.equal(makePortalAnswer({ company: "Acme", role: "", interest: "Interested.", evidence: "Tested." }), "");
});
