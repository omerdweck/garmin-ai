/**
 * The phone's keyboard. It covers the page without resizing it, so whatever
 * is fixed to the bottom has to be told: while it is open the root element
 * has the class `keyboard-open`, and --keyboard-lift is how far the visible
 * area's bottom edge is above the bottom that `position: fixed` uses (iOS
 * scrolls the page under the keyboard, so this is often 0). The styles are
 * in glass.css ("the keyboard").
 */

// Taller than any browser toolbar that slides away, shorter than any keyboard.
const MIN_KEYBOARD = 150;
const TYPES_NOTHING = /^(button|checkbox|color|file|image|radio|range|reset|submit)$/;

function isTyping(): boolean {
  const el = document.activeElement;
  if (el instanceof HTMLInputElement) return !TYPES_NOTHING.test(el.type);
  return el instanceof HTMLTextAreaElement || (el instanceof HTMLElement && el.isContentEditable);
}

export function watchKeyboard(): void {
  const view = window.visualViewport;
  if (!view || !window.matchMedia("(pointer: coarse)").matches) return;
  const root = document.documentElement;

  // Where `bottom: 0` really is. Measured, because iOS and Android disagree
  // on what window.innerHeight means while the keyboard is open.
  const edge = document.createElement("div");
  edge.setAttribute("aria-hidden", "true");
  edge.style.cssText = "position:fixed;bottom:0;left:0;width:0;height:0;visibility:hidden;pointer-events:none";
  document.body.append(edge);

  // The tallest the visible area has been at this width: its height with no keyboard.
  let width = view.width;
  let full = view.height;

  const update = () => {
    if (view.scale > 1.01) return; // pinch zoom shrinks the visible area too
    if (Math.abs(view.width - width) > 1) {
      width = view.width; // rotated: start measuring again
      full = isTyping() ? Math.max(view.height, root.clientHeight) : view.height;
    }
    full = Math.max(full, view.height);
    const open = isTyping() && full - view.height > MIN_KEYBOARD;
    root.classList.toggle("keyboard-open", open);
    if (!open) return void root.style.removeProperty("--keyboard-lift");
    const lift = edge.getBoundingClientRect().bottom - (view.offsetTop + view.height);
    root.style.setProperty("--keyboard-lift", `${Math.max(0, Math.round(lift))}px`);
  };

  view.addEventListener("resize", update);
  view.addEventListener("scroll", update);
  // Leaving a field for another one is not closing the keyboard: look once focus has settled.
  document.addEventListener("focusin", () => requestAnimationFrame(update));
  document.addEventListener("focusout", () => requestAnimationFrame(update));
}
