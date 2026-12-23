/**
 * The profile circle: a photo the person chose, or their initials in Latin
 * letters. One small store, so changing it in the menu changes it everywhere.
 */
import { useEffect, useSyncExternalStore } from "react";
import { apiGet, request } from "./api";

export type Avatar = { photo: string | null; initials: string | null };

const SIZE = 256;

let current: Avatar | null = null;
let asked = false;
const listeners = new Set<() => void>();

function set(next: Avatar) {
  current = next;
  listeners.forEach((fn) => fn());
}

/** Null until the first answer. */
export function useAvatar(): Avatar | null {
  useEffect(() => {
    if (asked) return;
    asked = true;
    apiGet<Avatar>("/api/avatar").then(set).catch(() => (asked = false));
  }, []);
  return useSyncExternalStore((fn) => (listeners.add(fn), () => listeners.delete(fn)), () => current);
}

/** Another person may log in on this page next. */
export function forgetAvatar() {
  current = null;
  asked = false;
}

export async function saveAvatar(changes: Partial<Avatar>): Promise<void> {
  set(await request<Avatar>("/api/avatar", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(changes),
  }));
}

const LATIN: Record<string, string> = {
  א: "A", ב: "B", ג: "G", ד: "D", ה: "H", ו: "V", ז: "Z", ח: "H", ט: "T", י: "Y", כ: "K", ל: "L",
  מ: "M", נ: "N", ס: "S", ע: "A", פ: "P", צ: "T", ק: "K", ר: "R", ש: "S", ת: "T",
};

function latin(word: string): string {
  const [first, second] = word;
  // The vowel is written by the letter after it: עומר is O, אילן is I.
  if ((first === "א" || first === "ע") && second === "ו") return "O";
  if ((first === "א" || first === "ע") && second === "י") return "I";
  return LATIN[first] ?? (/[a-z]/i.test(first) ? first.toUpperCase() : "");
}

/** A guess the person can correct: the first and last name's letters, or the email's first. */
export function guessInitials(name: string, email?: string | null): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  const ends = words.length > 1 ? [words[0], words[words.length - 1]] : words;
  return ends.map(latin).join("") || (email ?? "").charAt(0).toUpperCase();
}

/**
 * The square the person framed, as a small JPEG in base64. Drawn again on a
 * canvas, so nothing else in the file (where it was taken, for one) leaves
 * the device.
 */
export function cropSquare(img: HTMLImageElement, x: number, y: number, side: number): string {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = SIZE;
  const ctx = canvas.getContext("2d")!;
  ctx.imageSmoothingQuality = "high";
  ctx.fillStyle = "#17181a"; // under a transparent PNG
  ctx.fillRect(0, 0, SIZE, SIZE);
  ctx.drawImage(img, x, y, side, side, 0, 0, SIZE, SIZE);
  return canvas.toDataURL("image/jpeg", 0.86).split(",")[1];
}
