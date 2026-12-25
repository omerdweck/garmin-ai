import { useEffect } from "react";
import { createPortal } from "react-dom";
import type { SyncOutcome } from "../hooks/useSync";
import { Icon } from "./icons";

const SHOWN_MS = 9_000;

/**
 * What the sync the member just asked for brought, and when the watch last
 * reached Garmin Connect. Shown even if the menu was closed meanwhile; in
 * the body, because the top bar's blur would trap a fixed element.
 */
export function SyncToast({ result, onClose }: { result: SyncOutcome; onClose: () => void }) {
  useEffect(() => {
    const timer = window.setTimeout(onClose, SHOWN_MS);
    return () => window.clearTimeout(timer);
  }, [result, onClose]);

  return createPortal(
    <div className="sync-toast" role="status">
      <Icon name="sync" size={20} />
      <div>
        <b>{result.title}</b>
        {result.watch && <p>{result.watch}</p>}
        {result.hint && <p>{result.hint}</p>}
      </div>
      <button type="button" aria-label="סגירה" onClick={onClose}>×</button>
    </div>,
    document.body,
  );
}
