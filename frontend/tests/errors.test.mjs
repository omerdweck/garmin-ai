/** What the member reads when a request failed, and the numbers typed into forms. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createServer } from "vite";

let vite, errors;
before(async () => {
  vite = await createServer({ server: { middlewareMode: true, hmr: false, ws: false }, appType: "custom", logLevel: "error", optimizeDeps: { noDiscovery: true } });
  errors = await vite.ssrLoadModule("/src/errors.ts");
});
after(() => vite.close());

test("technical text never reaches the member", () => {
  for (const said of ["Failed to fetch", "Load failed", "/api/feedback: 500", "/api/feedback: 422", ""]) {
    assert.equal(errors.failureText(new Error(said), "לא נשלח."), "לא נשלח.");
  }
  assert.equal(errors.failureText("boom", "לא נשלח."), "לא נשלח.");
});

test("our own words do, and too many requests is said as such", () => {
  assert.equal(errors.failureText(new Error("הטקסט ארוך מדי."), "לא נשלח."), "הטקסט ארוך מדי.");
  assert.match(errors.failureText(new Error("/api/feedback: 429"), "לא נשלח."), /יותר מדי/);
});

test("only a whole number is a number", () => {
  const cases = { 320: 320, " 320 ": 320, "1,500": 1500, 0: 0, "": null, abc: null, "-5": null, "12.5": null, "1e9": null, "1,5": null, NaN: null, "9999999999": null };
  for (const [typed, wanted] of Object.entries(cases)) assert.equal(errors.wholeNumber(typed), wanted, typed);
});
