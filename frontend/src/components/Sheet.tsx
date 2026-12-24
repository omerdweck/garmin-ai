import { useEffect, useRef, type CSSProperties, type ReactNode } from "react";
import { Icon } from "./icons";

/**
 * A dialog over the page. The browser's own <dialog>: it traps the
 * focus, closes on Escape and gives the focus back to what opened it.
 */
export function Sheet({ title, sub, narrow, className, style, onClose, children }: {
  title: string; sub?: ReactNode; narrow?: boolean; className?: string; style?: CSSProperties; onClose(): void; children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, []);
  return (
    <dialog
      ref={ref} className={["sheet", narrow && "narrow", className].filter(Boolean).join(" ")} style={style} aria-label={title} onClose={(e) => { e.stopPropagation(); onClose(); }}
      onClick={(e) => e.target === ref.current && ref.current.close()}
      // Escape closes this sheet only, not the layer under it (App's useWebBack).
      onKeyDown={(e) => e.key === "Escape" && e.stopPropagation()}
    >
      <div className="ch">
        <div>
          <h2>{title}</h2>
          {sub && <p className="sub">{sub}</p>}
        </div>
        <button type="button" className="icon-button" aria-label="סגירה" onClick={() => ref.current?.close()}><Icon name="close" size={20} /></button>
      </div>
      {children}
    </dialog>
  );
}
