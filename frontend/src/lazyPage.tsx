import { Component, lazy, type ComponentType, type ReactNode } from "react";

/*
 * Screens that load only when opened. An app left open on a phone across a
 * deploy asks for a file that no longer exists; without this the tap did
 * nothing, or left an empty page.
 */

const RELOADED = "reloaded-for";

/**
 * React.lazy that survives a deploy: when the screen's file is gone, the page
 * reloads at `url` (the same screen, from the new build). Once a minute at
 * most, so a file that really can't load ends in the message below.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any -- React.lazy's own bound
export function lazyPage<T extends ComponentType<any>>(load: () => Promise<{ default: T }>, url: string) {
  return lazy(() => load().catch((err: unknown): Promise<{ default: T }> => {
    let last = 0;
    try {
      last = Number(sessionStorage.getItem(RELOADED));
      sessionStorage.setItem(RELOADED, String(Date.now()));
    } catch {
      throw err; // no storage: nothing would stop a reload loop
    }
    if (Date.now() - last < 60_000) throw err;
    window.location.replace(url);
    return new Promise(() => {}); // the skeleton stays until the page is replaced
  }));
}

/** Any screen that breaks says so, instead of leaving an empty page. */
export class ScreenError extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <main className="center">
        <div>
          <div className="brand"><b>Garmin</b><span>Assistant</span></div>
          <h1>המסך לא נטען</h1>
          <p>בדרך כלל טעינה מחדש פותרת את זה.</p>
          <button type="button" className="btn primary" onClick={() => window.location.replace("/")}>טעינה מחדש</button>
        </div>
      </main>
    );
  }
}
