import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { tg } from "./telegram";
// Listens for Android's install prompt from the first moment; it fires once, early.
import "./push";
import "./theme.css";
import "./desktop.css";
import "./glass.css";
import { startGlass } from "./glass";

/**
 * The app is always dark, whatever Telegram or the phone is set to: glass
 * needs a dark page behind it. Telegram's header and background are painted
 * in our page color, so the window has no seam where its frame meets the page.
 */
function paintFrame() {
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

paintFrame();
if (!tg) {
  document.documentElement.classList.add("web"); // styles only the website needs (desktop.css)
  // The website only: notifications and the offline page (public/sw.js).
  // Inside Telegram the bot is the notification channel.
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => void navigator.serviceWorker.register("/sw.js").catch(() => {}));
  }
}
if (tg) {
  tg.onEvent("themeChanged", paintFrame);
  tg.ready();
  tg.expand();
}

startGlass();
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <div className="aurora" aria-hidden="true" />
    <App />
  </StrictMode>,
);
