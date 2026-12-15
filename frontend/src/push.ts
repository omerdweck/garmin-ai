/**
 * Phone notifications for the website (Web Push) - never inside Telegram,
 * where the bot's own messages are the notifications.
 *
 * Where it works:
 *  - Android (Chrome, Samsung, Firefox, Edge) and desktop browsers: in the
 *    browser itself, installed or not.
 *  - iPhone/iPad (iOS 16.4+): only once the site is added to the home screen
 *    and opened from there. In Safari's tab the API simply doesn't exist, so
 *    the card explains how to install instead of offering a button.
 *
 * The browser asks the user only on a tap (iOS refuses otherwise), so
 * enablePush() must be called straight from a click handler.
 */

import { apiGet, apiPost } from "./api";

export type PushState =
  | "ios-install"  // iPhone in a Safari tab: install first
  | "unsupported"  // this browser has no Web Push at all
  | "server-off"   // the server has no keys yet
  | "denied"       // the user blocked notifications for this site
  | "on"
  | "off";

export function isIos(): boolean {
  // iPadOS reports itself as a Mac; a touch screen gives it away.
  return /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
}

export function isStandalone(): boolean {
  return window.matchMedia("(display-mode: standalone)").matches || (navigator as { standalone?: boolean }).standalone === true;
}

function supported(): boolean {
  return "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
}

let keyCache: Promise<string | null> | null = null;
function serverKey(): Promise<string | null> {
  keyCache ??= apiGet<{ public_key: string | null }>("/api/push/key").then((r) => r.public_key);
  return keyCache;
}

function keyBytes(base64url: string): Uint8Array<ArrayBuffer> {
  const base64 = (base64url + "=".repeat((4 - (base64url.length % 4)) % 4)).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(base64);
  const bytes = new Uint8Array(new ArrayBuffer(raw.length));
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
  return bytes;
}

async function currentSubscription(): Promise<PushSubscription | null> {
  const reg = await navigator.serviceWorker.getRegistration();
  return reg ? reg.pushManager.getSubscription() : null;
}

function save(sub: PushSubscription): Promise<void> {
  const json = sub.toJSON();
  return apiPost("/api/push/subscribe", { endpoint: json.endpoint, keys: json.keys });
}

export async function pushState(): Promise<PushState> {
  if (!supported()) return isIos() && !isStandalone() ? "ios-install" : "unsupported";
  if (!(await serverKey())) return "server-off";
  if (Notification.permission === "denied") return "denied";
  const sub = Notification.permission === "granted" ? await currentSubscription() : null;
  if (!sub) return "off";
  // Keep the server's copy in step: it is dropped there when the push
  // service once said "gone", or moved when someone else logged in here.
  void save(sub).catch(() => {});
  return "on";
}

export async function enablePush(): Promise<PushState> {
  const key = await serverKey();
  if (!key) return "server-off";
  const permission = await Notification.requestPermission();
  if (permission !== "granted") return permission === "denied" ? "denied" : "off";
  const reg = await navigator.serviceWorker.ready;
  const sub =
    (await reg.pushManager.getSubscription()) ??
    (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(key) }));
  await save(sub);
  return "on";
}

/** This browser stops receiving - on "turn off", and on logout (a shared computer). */
export async function disablePush(): Promise<void> {
  if (!supported()) return;
  const sub = await currentSubscription();
  if (!sub) return;
  await apiPost("/api/push/unsubscribe", { endpoint: sub.endpoint }).catch(() => {});
  await sub.unsubscribe().catch(() => false);
}

// ---- Android's "install app" prompt -----------------------------------------

type InstallEvent = Event & { prompt(): Promise<void>; userChoice: Promise<{ outcome: string }> };
let installEvent: InstallEvent | null = null;
const installListeners = new Set<() => void>();

if (typeof window !== "undefined") {
  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault(); // shown from our own button instead of the browser's mini-bar
    installEvent = e as InstallEvent;
    installListeners.forEach((fn) => fn());
  });
  window.addEventListener("appinstalled", () => {
    installEvent = null;
    installListeners.forEach((fn) => fn());
  });
}

export function canInstall(): boolean {
  return installEvent !== null;
}

export function onInstallChange(fn: () => void): () => void {
  installListeners.add(fn);
  return () => installListeners.delete(fn);
}

export async function install(): Promise<void> {
  if (!installEvent) return;
  const event = installEvent;
  installEvent = null;
  await event.prompt();
  await event.userChoice.catch(() => null);
  installListeners.forEach((fn) => fn());
}
