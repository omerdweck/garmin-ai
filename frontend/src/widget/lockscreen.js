// Garmin AI lock screen widget, for the Scriptable app.
// Made for you by the website's settings page. Keep it private: the key below
// reads your numbers. To cancel it, use the same settings page.
//
// Widget parameter: empty = readiness, "נתונים" = steps, resting HR, Body Battery.

const SITE = "__SITE__";
const KEY = "__KEY__";
const NUMBERS = "נתונים";

const files = FileManager.local();
const cachePath = files.joinPath(files.documentsDirectory(), "garmin-ai-widget.json");

// The last good answer is kept, so a moment without reception shows older
// numbers (with their time) rather than an error.
async function load() {
  try {
    const request = new Request(`${SITE}/api/widget/data`);
    request.headers = { Authorization: `Bearer ${KEY}` };
    request.timeoutInterval = 15;
    const text = await request.loadString();
    const status = request.response.statusCode;
    if (status === 401 || status === 403) return { error: "הווידג'ט נותק. יוצרים חדש בהגדרות האתר" };
    if (status !== 200) throw new Error(`status ${status}`);
    const data = JSON.parse(text);
    files.writeString(cachePath, text);
    return data;
  } catch (e) {
    console.log(String(e));
    if (files.fileExists(cachePath)) return JSON.parse(files.readString(cachePath));
    return { error: "אין חיבור לשרת" };
  }
}

const two = (n) => String(n).padStart(2, "0");
const orDash = (value) => (value === null || value === undefined ? "–" : String(value));
const thousands = (value) => orDash(value).replace(/\B(?=(\d{3})+$)/g, ",");

function syncedAt(iso) {
  if (!iso) return "עוד לא סונכרן";
  const at = new Date(iso);
  const time = `${two(at.getHours())}:${two(at.getMinutes())}`;
  const today = at.toDateString() === new Date().toDateString();
  return today ? `עודכן ${time}` : `עודכן ${at.getDate()}.${at.getMonth() + 1} ${time}`;
}

// Everything is centered, so it reads the same whichever way iOS lays out rows.
function line(parent, text, font, opacity = 1) {
  const row = parent.addText(text);
  row.font = font;
  row.textOpacity = opacity;
  row.lineLimit = 1;
  row.minimumScaleFactor = 0.6;
  row.centerAlignText();
  return row;
}

function readinessDetail(r) {
  const parts = [];
  if (r.score !== null) parts.push(`מוכנות ${r.score}`);
  if (r.sleep_minutes !== null) parts.push(`שינה ${Math.floor(r.sleep_minutes / 60)}:${two(r.sleep_minutes % 60)}`);
  return parts.join(" · ");
}

function drawReadiness(widget, data) {
  const r = data.readiness;
  if (!r) return line(widget, "אין עדיין נתונים להיום", Font.semiboldSystemFont(14));
  line(widget, r.title, Font.boldSystemFont(15));
  line(widget, r.advice, Font.systemFont(12));
  line(widget, readinessDetail(r) || syncedAt(data.synced_at), Font.systemFont(12), 0.8);
}

function drawNumbers(widget, data) {
  const n = data.numbers;
  const row = widget.addStack();
  row.layoutHorizontally();
  const cells = [
    [orDash(n.body_battery), "Battery"],
    [orDash(n.resting_hr), "דופק מנוחה"],
    [thousands(n.steps), "צעדים"],
  ];
  cells.forEach(([value, label], i) => {
    if (i > 0) row.addSpacer();
    const cell = row.addStack();
    cell.layoutVertically();
    for (const [text, font, opacity] of [
      [value, Font.boldSystemFont(18), 1],
      [label, Font.systemFont(10), 0.8],
    ]) {
      // A spacer on each side is how Scriptable centers inside a column.
      const centered = cell.addStack();
      centered.addSpacer();
      line(centered, text, font, opacity);
      centered.addSpacer();
    }
  });
  widget.addSpacer(3);
  line(widget, syncedAt(data.synced_at), Font.systemFont(10), 0.7);
}

// The small round widget has room for one number.
function drawCircle(widget, data, numbers) {
  widget.addAccessoryWidgetBackground = true;
  const value = numbers ? data.numbers.body_battery : data.readiness?.score;
  line(widget, orDash(value), Font.boldSystemFont(20));
  line(widget, numbers ? "Battery" : "מוכנות", Font.systemFont(9));
}

function build(data, family, numbers) {
  const widget = new ListWidget();
  // A hint only: iOS decides when to actually run this again.
  widget.refreshAfterDate = new Date(Date.now() + 15 * 60 * 1000);
  widget.url = SITE;
  if (data.error) line(widget, data.error, Font.systemFont(12));
  else if (family === "accessoryCircular") drawCircle(widget, data, numbers);
  else if (family === "accessoryInline") {
    const n = data.numbers;
    const readiness = data.readiness ? data.readiness.title : "אין עדיין נתונים";
    line(widget, numbers ? `${thousands(n.steps)} צעדים · דופק ${orDash(n.resting_hr)}` : readiness, Font.systemFont(12));
  } else if (numbers) drawNumbers(widget, data);
  else drawReadiness(widget, data);
  return widget;
}

const data = await load();
if (config.runsInWidget || config.runsInAccessoryWidget) {
  const numbers = (args.widgetParameter ?? "").trim() === NUMBERS;
  Script.setWidget(build(data, config.widgetFamily, numbers));
} else {
  // Run inside the app: show both, one after the other.
  await build(data, "accessoryRectangular", false).presentAccessoryRectangular();
  await build(data, "accessoryRectangular", true).presentAccessoryRectangular();
}
Script.complete();
