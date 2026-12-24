/**
 * Looks over the screen that is open, for mistakes that can be measured.
 * In the console of the dev server: (await import("/dev/audit.mjs")).audit(), or .auditAll() for every screen
 *
 * Reports sideways scrolling, text that is cut off, text too faint for its
 * background (WCAG AA), and targets under 44px. Text over a picture or a
 * gradient is skipped: its background can't be read from the styles. So is
 * the chosen option of a switch.
 */

const parse = (c) => {
  const m = c.match(/[\d.]+/g)?.map(Number);
  if (!m) return null;
  const [r, g, b, a = 1] = c.startsWith("color(srgb") ? [m[0] * 255, m[1] * 255, m[2] * 255, m[3] ?? 1] : m;
  return [r, g, b, a];
};
const over = (top, under) => [0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3])).concat(1);
const light = (c) => {
  const [r, g, b] = c.map((v) => { const x = v / 255; return x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4; });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a, b) => { const [x, y] = [light(a), light(b)].sort((m, n) => n - m); return (x + 0.05) / (y + 0.05); };

/** The solid color behind an element, or null when a picture is in the way. */
function backdrop(el) {
  const layers = [];
  for (let e = el; e; e = e.parentElement) {
    const s = getComputedStyle(e);
    if (s.backgroundImage !== "none" && e.tagName !== "SELECT") return null;
    const c = parse(s.backgroundColor);
    if (c && c[3] > 0) layers.push(c);
    if (c && c[3] === 1) break;
  }
  return layers.reverse().reduce((under, top) => over(top, under), parse(getComputedStyle(document.body).backgroundColor));
}

const name = (el) => `${el.tagName.toLowerCase()}${typeof el.className === "string" && el.className ? "." + el.className.trim().split(/\s+/).join(".") : ""} "${(el.textContent || el.getAttribute("aria-label") || "").trim().slice(0, 30)}"`;

export function audit(root = document.querySelector("dialog[open]") ?? document.body) {
  const out = { sideways: document.documentElement.scrollWidth - innerWidth, down: document.documentElement.scrollHeight - innerHeight, cut: [], faint: [], small: [] };
  for (const el of root.querySelectorAll("*")) {
    if (!el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
    const box = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    if (el.matches("button, a, select, input:not([type=checkbox]):not([type=file]), [role=button]")) {
      // A small mark may have a bigger press area around it (::before, ::after).
      const grown = ["::before", "::after"].some((p) => { const s = getComputedStyle(el, p); return s.content !== "none" && s.position === "absolute" && parseFloat(s.height) >= 44; });
      if ((box.height < 43.5 || box.width < 43.5) && !grown) out.small.push(`${name(el)} ${Math.round(box.width)}x${Math.round(box.height)}`);
    }
    const own = [...el.childNodes].filter((n) => n.nodeType === 3 && n.textContent.trim());
    if (!own.length || el.closest("svg, option, canvas")) continue;
    if (el.scrollWidth > el.clientWidth + 1 && style.overflowX !== "visible" && el.clientWidth > 0 && !/auto|scroll/.test(style.overflowX)) out.cut.push(name(el));
    // The chosen option lies on a knob that is its sibling, not its parent.
    if (el.closest(":disabled, [aria-pressed=true], [aria-current], [aria-selected=true]")) continue;
    const behind = backdrop(el);
    const ink = parse(style.color);
    if (!behind || !ink) continue;
    const size = parseFloat(style.fontSize);
    const need = size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700) ? 3 : 4.5;
    const got = contrast(over(ink, behind), behind);
    if (got < need) out.faint.push(`${name(el)} ${got.toFixed(2)}<${need}`);
  }
  for (const key of ["cut", "faint", "small"]) out[key] = [...new Set(out[key])];
  return out;
}

/** Every tab and the pages behind them, in light and in dark, at this window size. Only what needs a look is returned. */
export async function auditAll() {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const still = document.head.appendChild(document.createElement("style"));
  still.textContent = "*, *::before, *::after { animation: none !important; transition: none !important; }";
  const root = document.documentElement;
  const was = root.dataset.theme;
  const $ = (s) => document.querySelector(s);
  const tab = (i) => () => document.querySelectorAll(".tabbar button")[i].click();
  const back = async () => { $(".web-back")?.click(); await wait(1500); };
  const steps = [["today", tab(0)], ["workouts", tab(1)], ["health", tab(2)], ["goals", tab(3)], ["records", tab(4)], ["coach", tab(5)],
    ["activity", async () => { tab(1)(); await wait(1500); [...document.querySelectorAll(".activity-name")].map((n) => n.closest("button")).find((b) => !b.textContent.includes("כוח")).click(); }, back],
    ["notifications", async () => { $(".bell, button[aria-label*='התראות']").click(); }, back],
    ["settings", async () => { $(".profile > .avatar").click(); await wait(400); [...document.querySelectorAll(".profile-menu button")].find((b) => b.textContent.includes("הגדרות")).click(); }, back]];
  const result = {};
  for (const [name, open, close] of steps) {
    try {
      await open();
      await wait(1800);
      for (const theme of ["light", "dark"]) {
        root.dataset.theme = theme;
        await wait(300);
        const { sideways, down, ...lists } = audit();
        const found = Object.fromEntries(Object.entries(lists).filter(([, v]) => v.length));
        result[`${name} ${theme}`] = { ...(sideways > 0 && { sideways }), ...(down > 0 && { down }), ...found };
      }
      await close?.();
    } catch (error) {
      result[name] = String(error);
    }
  }
  root.dataset.theme = was;
  still.remove();
  return result;
}
