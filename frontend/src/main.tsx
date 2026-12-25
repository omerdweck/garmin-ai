import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { watchKeyboard } from "./keyboard";
import { ScreenError } from "./lazyPage";
import { tg } from "./telegram";
// Listens for Android's install prompt from the first moment; it fires once, early.
import "./push";
import "./theme.css";
import "./desktop.css";
import "./glass.css";

/**
 * Light or dark, from Telegram's own setting - so the Mini App opens in
 * the same mode as the chat behind it, and follows when the user switches.
 * On the website it follows the device. Telegram's header and background are
 * painted in our page color, so the window has no seam where its frame meets
 * the page.
 */
function applyTheme() {
  const dark = tg ? tg.colorScheme === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  const bg = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim();
  // The phone's status bar and the app switcher take this color when the
  // website is installed on the home screen.
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", bg);
  if (tg) {
    try {
      tg.setHeaderColor(bg);
      tg.setBackgroundColor(bg);
    } catch {
      /* clients older than Bot API 6.1 */
    }
  }
}

applyTheme();
if (!tg) {
  document.documentElement.classList.add("web"); // styles only the website needs (desktop.css)
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyTheme);
  // The website only: notifications and the offline page (public/sw.js).
  // Inside Telegram the bot is the notification channel.
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => void navigator.serviceWorker.register("/sw.js").catch(() => {}));
  }
}
if (tg) {
  tg.onEvent("themeChanged", applyTheme);
  tg.ready();
  tg.expand();
}

watchKeyboard();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ScreenError><App /></ScreenError>
  </StrictMode>,
);
