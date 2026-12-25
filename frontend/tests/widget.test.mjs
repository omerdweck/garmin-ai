/**
 * The lock screen script, run against a stand-in for Scriptable: what each
 * widget says, and that missing numbers or a lost connection never break it.
 */
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

const source = (await readFile(new URL("../src/widget/lockscreen.js", import.meta.url), "utf8"))
  .replace("__SITE__", "https://site.example").replace("__KEY__", "secret");
const AsyncFunction = (async () => {}).constructor;

const now = new Date();
const DATA = {
  synced_at: now.toISOString(),
  readiness: { level: "normal", title: "מוכן לאימון כרגיל", advice: "אפשר להתאמן כמתוכנן", score: 68, sleep_minutes: 425 },
  numbers: { steps: 8432, resting_hr: 52, body_battery: 41 },
};

async function run({ body = DATA, status = 200, offline = false, parameter = null, family = "accessoryRectangular", inApp = false, cached = null }) {
  const texts = [], sent = [], shown = [], store = new Map();
  if (cached) store.set("docs/garmin-ai-widget.json", JSON.stringify(cached));
  class Stack {
    addText(text) { assert.equal(typeof text, "string"); texts.push(text); return { centerAlignText() {} }; }
    addStack() { return new Stack(); }
    addSpacer() {}
    layoutHorizontally() {}
    layoutVertically() {}
  }
  class ListWidget extends Stack {
    async presentAccessoryRectangular() { shown.push("rect"); }
  }
  class Request {
    constructor(url) { this.url = url; }
    async loadString() {
      sent.push({ url: this.url, headers: this.headers });
      if (offline) throw new Error("offline");
      this.response = { statusCode: status };
      return typeof body === "string" ? body : JSON.stringify(body);
    }
  }
  const files = {
    joinPath: (a, b) => `${a}/${b}`, documentsDirectory: () => "docs",
    fileExists: (p) => store.has(p), readString: (p) => store.get(p), writeString: (p, t) => store.set(p, t),
  };
  const font = () => ({});
  let widget = null;
  const env = {
    ListWidget, Request, FileManager: { local: () => files },
    Font: { systemFont: font, boldSystemFont: font, semiboldSystemFont: font },
    config: { runsInWidget: false, runsInAccessoryWidget: !inApp, widgetFamily: inApp ? null : family },
    args: { widgetParameter: parameter }, console: { log() {} },
    Script: { setWidget: (w) => (widget = w), complete() {} },
  };
  await new AsyncFunction(...Object.keys(env), source)(...Object.values(env));
  return { texts, sent, shown, store, widget };
}

test("readiness is the default, and the key travels in the header", async () => {
  const { texts, sent, widget } = await run({});
  assert.deepEqual(texts, ["מוכן לאימון כרגיל", "אפשר להתאמן כמתוכנן", "מוכנות 68 · שינה 7:05"]);
  assert.deepEqual(sent, [{ url: "https://site.example/api/widget/data", headers: { Authorization: "Bearer secret" } }]);
  assert.ok(widget.refreshAfterDate > now);
});

test("the parameter switches to the plain numbers", async () => {
  const { texts } = await run({ parameter: " נתונים " });
  assert.deepEqual(texts.slice(0, 6), ["41", "Battery", "52", "דופק מנוחה", "8,432", "צעדים"]);
  assert.match(texts[6], /^עודכן \d\d:\d\d$/);
});

test("missing numbers are dashes, and zero is a number", async () => {
  const { texts } = await run({ parameter: "נתונים", body: { ...DATA, synced_at: null, numbers: { steps: 0, resting_hr: null, body_battery: null } } });
  assert.deepEqual(texts, ["–", "Battery", "–", "דופק מנוחה", "0", "צעדים", "עוד לא סונכרן"]);
});

test("numbers from another day carry the date", async () => {
  const { texts } = await run({ parameter: "נתונים", body: { ...DATA, synced_at: "2020-03-05T10:00:00Z" } });
  assert.match(texts.at(-1), /^עודכן 5\.3 /);
});

test("no readiness yet, or one without a score and a night", async () => {
  assert.deepEqual((await run({ body: { ...DATA, readiness: null } })).texts, ["אין עדיין נתונים להיום"]);
  const bare = await run({ body: { ...DATA, readiness: { ...DATA.readiness, score: null, sleep_minutes: null } } });
  assert.match(bare.texts[2], /^עודכן/);
});

test("without reception, or when the server fails, the last answer is shown", async () => {
  for (const problem of [{ offline: true }, { status: 502, body: "<html>" }]) {
    assert.equal((await run({ ...problem, cached: DATA })).texts[0], "מוכן לאימון כרגיל");
    assert.deepEqual((await run(problem)).texts, ["אין חיבור לשרת"]);
  }
});

test("a cancelled key says so instead of showing old numbers", async () => {
  const { texts } = await run({ status: 401, body: {}, cached: DATA });
  assert.equal(texts.length, 1);
  assert.match(texts[0], /נותק/);
});

test("the round and one-line shapes, and running inside the app", async () => {
  assert.deepEqual((await run({ family: "accessoryCircular" })).texts, ["68", "מוכנות"]);
  assert.deepEqual((await run({ family: "accessoryCircular", parameter: "נתונים" })).texts, ["41", "Battery"]);
  assert.deepEqual((await run({ family: "accessoryInline", parameter: "נתונים" })).texts, ["8,432 צעדים · דופק 52"]);
  assert.equal((await run({ inApp: true })).shown.length, 2);
});
