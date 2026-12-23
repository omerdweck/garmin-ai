/**
 * What CSS alone can't do for the glass (glass.css has the rest):
 *  - a sheen that follows the pointer over a card
 *  - real refraction at a surface's edge. Only Chromium runs an SVG filter
 *    inside backdrop-filter; Safari and Firefox keep the blur and the rim.
 *
 * Cards are found by class rather than wired one by one, so every screen
 * gets the same material. On phones cards have no live blur at all (scrolling
 * stays smooth), so there the lens goes to the tab bar only.
 */

const NS = "http://www.w3.org/2000/svg";
const WIDE = "(hover: hover) and (min-width: 900px)";
const MAX_AREA = 900_000; // a map this big costs more than the edge is worth

const chromium = "userAgentData" in navigator;
const allowed = () => chromium && !matchMedia("(prefers-reduced-transparency: reduce), (prefers-contrast: more)").matches;

function node(name: string, attrs: Record<string, string | number>, parent: Element): Element {
  const el = document.createElementNS(NS, name);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
  parent.append(el);
  return el;
}

/** A displacement map of a rounded rectangle: neutral inside, bending outwards at the rim. */
function rimMap(w: number, h: number, radius: number, rim: number): string {
  const r = Math.min(radius, h / 2, w / 2);
  const edge = Math.min(rim, h / 2.5);
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d")!;
  const image = ctx.createImageData(w, h);
  for (let j = 0; j < h; j++) {
    for (let i = 0; i < w; i++) {
      const px = i + 0.5 - w / 2;
      const py = j + 0.5 - h / 2;
      const qx = Math.abs(px) - (w / 2 - r);
      const qy = Math.abs(py) - (h / 2 - r);
      const ox = Math.max(qx, 0);
      const oy = Math.max(qy, 0);
      const len = Math.hypot(ox, oy);
      const depth = r - len - Math.min(Math.max(qx, qy), 0);
      let nx = 0;
      let ny = 0;
      if (len > 0) {
        nx = (ox / len) * Math.sign(px);
        ny = (oy / len) * Math.sign(py);
      } else if (qx > qy) nx = Math.sign(px);
      else ny = Math.sign(py);
      const k = depth < edge ? (1 - Math.max(depth, 0) / edge) ** 2 : 0;
      const o = (j * w + i) * 4;
      image.data[o] = 128 - nx * k * 127;
      image.data[o + 1] = 128 - ny * k * 127;
      image.data[o + 2] = 128;
      image.data[o + 3] = 255;
    }
  }
  ctx.putImageData(image, 0, 0);
  return canvas.toDataURL();
}

let defs: SVGSVGElement;
let count = 0;
type Lens = { id: string; size: string; bend: number; rim: number };
const lenses = new Map<HTMLElement, Lens>();
const pending = new Set<HTMLElement>();
let timer: number | undefined;

function build(el: HTMLElement, lens: Lens) {
  const w = el.offsetWidth;
  const h = el.offsetHeight;
  if (!w || !h || lens.size === `${w}x${h}`) return;
  lens.size = `${w}x${h}`;
  document.getElementById(lens.id)?.remove();
  if (w * h > MAX_AREA) return el.classList.remove("lens");
  const filter = node("filter", {
    id: lens.id, x: 0, y: 0, width: w, height: h, filterUnits: "userSpaceOnUse", "color-interpolation-filters": "sRGB",
  }, defs);
  const radius = parseFloat(getComputedStyle(el).borderRadius) || 0;
  node("feImage", { href: rimMap(w, h, radius, lens.rim), x: 0, y: 0, width: w, height: h, result: "m" }, filter);
  node("feDisplacementMap", { in: "SourceGraphic", in2: "m", scale: lens.bend, xChannelSelector: "R", yChannelSelector: "G" }, filter);
  el.style.setProperty("--lens", `url(#${lens.id})`);
  el.classList.add("lens");
}

// A card being resized redraws its map once it settles, not on every frame.
const sizes = new ResizeObserver((entries) => {
  entries.forEach((e) => pending.add(e.target as HTMLElement));
  window.clearTimeout(timer);
  timer = window.setTimeout(() => {
    pending.forEach((el) => {
      const lens = lenses.get(el);
      if (lens && el.isConnected) build(el, lens);
    });
    pending.clear();
  }, 160);
});

function sweep() {
  for (const [el, lens] of lenses) {
    if (el.isConnected) continue;
    sizes.unobserve(el);
    document.getElementById(lens.id)?.remove();
    lenses.delete(el);
  }
  const wide = matchMedia(WIDE).matches;
  const add = (selector: string, bend: number, rim: number) =>
    document.querySelectorAll<HTMLElement>(selector).forEach((el) => {
      if (lenses.has(el)) return;
      lenses.set(el, { id: `lens-${count++}`, size: "", bend, rim });
      sizes.observe(el);
    });
  add(".tabbar", 40, 18);
  if (wide) add(".app:not(.admin-page) .card, .act-page .act-card", 70, 30);
}

export function startGlass() {
  document.addEventListener("pointermove", (e) => {
    if (e.pointerType === "touch") return;
    const card = (e.target as Element | null)?.closest?.<HTMLElement>(".card");
    if (!card) return;
    const box = card.getBoundingClientRect();
    card.style.setProperty("--mx", `${e.clientX - box.left}px`);
    card.style.setProperty("--my", `${e.clientY - box.top}px`);
  }, { passive: true });

  if (!allowed()) return;
  defs = document.createElementNS(NS, "svg");
  defs.setAttribute("width", "0");
  defs.setAttribute("height", "0");
  defs.setAttribute("aria-hidden", "true");
  defs.style.position = "absolute";
  document.body.append(defs);

  let queued = false;
  new MutationObserver(() => {
    if (queued) return;
    queued = true;
    window.setTimeout(() => {
      queued = false;
      sweep();
    }, 120);
  }).observe(document.getElementById("root")!, { childList: true, subtree: true });
}
