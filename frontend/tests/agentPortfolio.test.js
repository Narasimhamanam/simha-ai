import assert from "node:assert/strict";
import { test } from "node:test";
import { appendPortfolio } from "../src/services/agentPortfolio.js";

test("portfolio is appended as labeled plain text without replacing the draft", () => {
  const body = "Hello, I am applying for the software role.";
  const url = "https://portfolio.example/projects";
  assert.equal(appendPortfolio(body, url).text, body + "\n\nPortfolio: " + url);
  assert.equal(appendPortfolio(body + "\n\nPortfolio: " + url, url).text, undefined);
  assert.equal(appendPortfolio(body, url, 30).text, undefined);
});

test("invalid, missing, or credential-bearing links do not change the draft", () => {
  for (const url of ["", undefined, "http://site.example/", "javascript:alert(1)", "https://user:pass@site.example/", "https://site.example/?secret=test", "https://site.example/\nExtra"]) {
    assert.equal(appendPortfolio("Hello", url).text, undefined);
  }
});
