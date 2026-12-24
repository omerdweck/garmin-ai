import { useState, type CSSProperties } from "react";
import { createPortal } from "react-dom";
import { EXPLANATIONS, type ExplainKey } from "../explanations";
import { Sheet } from "./Sheet";

const GAP = 8;
const WIDTH = 360;

/** Beside the mark, on the side of it that has more room. */
function beside(mark: DOMRect): CSSProperties {
  const below = window.innerHeight - mark.bottom;
  const under = below >= Math.min(380, mark.top);
  return {
    left: Math.max(GAP, Math.min(mark.left, window.innerWidth - WIDTH - GAP)),
    right: "auto",
    ...(under ? { top: mark.bottom + GAP, bottom: "auto" } : { top: "auto", bottom: window.innerHeight - mark.top + GAP }),
    maxHeight: (under ? below : mark.top) - 2 * GAP,
    margin: 0,
  };
}

/**
 * The small question mark at the top left of a chart. It opens a bubble
 * beside it on a computer, and in the middle of the screen on a phone. Clear
 * glass over the page, and a dialog either way: it closes on Escape and on a press outside.
 */
export function Explain({ of }: { of: ExplainKey }) {
  const [place, setPlace] = useState<CSSProperties | null>(null);
  const text = EXPLANATIONS[of];
  return (
    // What happens in here stays here: the card around it may be a button.
    <span className="explain" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
      <button
        type="button" aria-label={`הסבר: ${text.title}`} aria-haspopup="dialog"
        onClick={(e) => setPlace(window.innerWidth >= 700 ? beside(e.currentTarget.getBoundingClientRect()) : {})}
      >
        ?
      </button>
      {/* Out of the card: its colors and its layout rules are not the bubble's. */}
      {place && createPortal(
        <Sheet title={text.title} className="explain-sheet" style={place} onClose={() => setPlace(null)}>
          <dl>
            <dt>מה זה</dt><dd>{text.what}</dd>
            <dt>איך זה מחושב</dt><dd>{text.how}</dd>
            <dt>איך קוראים את זה</dt><dd>{text.read}</dd>
            {"limits" in text && <><dt>כדאי לדעת</dt><dd>{text.limits}</dd></>}
          </dl>
        </Sheet>,
        document.body,
      )}
    </span>
  );
}
