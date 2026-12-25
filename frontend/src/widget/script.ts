/** The Scriptable script with this site's address and the member's key filled in. */

import source from "./lockscreen.js?raw";

export const widgetScript = (site: string, key: string) =>
  source.replace("__SITE__", () => site).replace("__KEY__", () => key);
