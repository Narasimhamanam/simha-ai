import test from "node:test";
import assert from "node:assert/strict";
import { parseInterviewInvite } from "../src/services/interviewInvite.js";

test("extracts explicit IST and IANA time zones without changing local wall time", () => {
  assert.deepEqual(parseInterviewInvite("Interview on 7 Jan 2027, 2:30 PM to 3:15 PM IST"), {
    start: "2027-01-07T14:30", end: "2027-01-07T15:15", timezone: "Asia/Kolkata",
  });
  assert.equal(parseInterviewInvite("2027-01-07 09:30–10:00 Europe/London").timezone, "Europe/London");
});

test("does not guess missing zones, ambiguous periods, multiple days or invalid dates", () => {
  for (const text of ["2027-01-07 9:30–10:00", "2027-01-07 9:30–10:00 PM IST",
    "2027-01-07 or 2027-01-08 9:30–10:00 IST", "2027-02-31 9:30–10:00 IST",
    "2027-01-07 11:30 PM–12:00 AM IST", "next week 9:30–10:00 IST",
    "2027-01-07 9:30–10:00 IST or UTC"]) assert.equal(parseInterviewInvite(text), null, text);
});
