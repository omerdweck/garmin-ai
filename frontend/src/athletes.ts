import { useEffect, useState } from "react";

/*
 * The AI-generated, fictional athletes (public/athletes). On a dark page they
 * are photos on black; on a light page the same figures, cut out of their
 * background (public/athletes/light), stand on the light card itself.
 */

const isLight = () => document.documentElement.dataset.theme !== "dark";

/** Follows data-theme (main.tsx), so a switch while the app is open changes the picture too. */
export function useLight(): boolean {
  const [light, setLight] = useState(isLight);
  useEffect(() => {
    const observer = new MutationObserver(() => setLight(isLight()));
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => observer.disconnect();
  }, []);
  return light;
}

/** The runner of trail-n is a few pixels tall without the landscape around him. */
const LIGHT: Record<string, string> = { "photos/swim-m": "swim-m", "photos/gym-n": "dumbbell-n", "athletes/trail-n": "dumbbell-n" };

export const athleteSrc = (photo: string, light: boolean): string =>
  light ? `/athletes/light/${LIGHT[photo] ?? photo.replace("athletes/", "")}.webp` : `/${photo}.jpg`;
