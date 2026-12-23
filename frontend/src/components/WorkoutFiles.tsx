import { useState } from "react";
import { downloadWorkout, type WorkoutFormat } from "../api";
import { tg } from "../telegram";
import { Icon } from "./icons";

/**
 * Download buttons for a workout (.fit and trainer files). Website only:
 * inside Telegram a download from the Mini App isn't reliable, and the bot
 * already sends the same files as documents.
 */
export function WorkoutFiles({ id, files, onError }: {
  id: number;
  files: WorkoutFormat[];
  onError?: (text: string) => void;
}) {
  const [busy, setBusy] = useState<WorkoutFormat | null>(null);
  if (tg || files.length === 0) return null;

  const get = async (format: WorkoutFormat) => {
    setBusy(format);
    const result = await downloadWorkout(id, format);
    setBusy(null);
    if (!result.ok) onError?.(result.message ?? "לא הצלחתי להכין את הקובץ.");
  };

  return (
    <span className="workout-files">
      {files.map((f) => (
        <button key={f} className="pl-btn small" disabled={busy !== null} onClick={() => get(f)}
          title={f === "fit" ? "קובץ לשעון Garmin" : "קובץ לטריינר"}>
          <Icon name="file" size={16} /><bdi dir="ltr">{busy === f ? "…" : `.${f}`}</bdi>
        </button>
      ))}
    </span>
  );
}
