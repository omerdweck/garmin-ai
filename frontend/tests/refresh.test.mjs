/**
 * Two tabs of one browser whose login ran out together. The refresh token is
 * traded for a new one each time, and the server takes an old one shown again
 * as theft and ends the session - so the tabs must take turns.
 *
 * Each tab is its own copy of src/api.ts; the server, the cookie jar and the
 * browser's lock are small stand-ins that keep the same rules.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import { createServer } from "vite";

const real = { fetch: globalThis.fetch, navigator: Object.getOwnPropertyDescriptor(globalThis, "navigator") };
const setNavigator = (value) => Object.defineProperty(globalThis, "navigator", { value, configurable: true });
afterEach(() => {
  globalThis.fetch = real.fetch;
  Object.defineProperty(globalThis, "navigator", real.navigator);
});

globalThis.window ??= {}; // no Telegram around it: the website

const open = [];
after(() => Promise.all(open.map((vite) => vite.close())));

/** A tab: api.ts loaded afresh, so it shares no variable with the other one. */
async function tab() {
  const vite = await createServer({ server: { middlewareMode: true, hmr: false, ws: false }, appType: "custom", logLevel: "error", optimizeDeps: { noDiscovery: true } });
  open.push(vite);
  return vite.ssrLoadModule("/src/api.ts");
}

function browser() {
  const jar = { access: "expired", refresh: 1 };
  const server = { current: 1, ended: false, refreshes: 0 };
  const pause = () => new Promise((r) => setTimeout(r, 5));
  globalThis.fetch = async (path) => {
    const sent = { ...jar }; // the cookies leave with the request
    await pause();
    if (path !== "/api/web/auth/refresh") {
      return new Response("{}", { status: sent.access === "fresh" && !server.ended ? 200 : 401 });
    }
    server.refreshes++;
    if (sent.refresh !== server.current) server.ended = true; // reuse: theft
    if (server.ended) return new Response("{}", { status: 401 });
    server.current++;
    await pause();
    Object.assign(jar, { access: "fresh", refresh: server.current });
    return new Response("{}", { status: 200 });
  };
  return server;
}

/** navigator.locks for one name: whoever asks waits for those before. */
function locks() {
  let last = Promise.resolve();
  return { request: (_name, work) => (last = last.then(work, work)) };
}

test("two tabs refreshing together both stay logged in", async () => {
  const [one, two] = [await tab(), await tab()];
  const server = browser();
  setNavigator({ locks: locks() });
  await Promise.all([one.apiGet("/api/me"), two.apiGet("/api/me"), one.apiGet("/api/today")]);
  assert.equal(server.ended, false);
  assert.equal(server.refreshes, 2); // one for each tab
});

test("a browser without locks still refreshes", async () => {
  const one = await tab();
  const server = browser();
  setNavigator({});
  await Promise.all([one.apiGet("/api/me"), one.apiGet("/api/today")]);
  assert.equal(server.refreshes, 1);
});
