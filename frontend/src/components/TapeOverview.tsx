import { MonitorPlay, Shuffle, TrendingUp, Undo2 } from "lucide-react";
import type { Clip } from "../utils/types";
import { buildUp, energyLevels, shuffled } from "../utils/order";
import { formatTime } from "../utils/time";
import Spinner from "./Spinner";

const GOAL = 60;
const button = "crt-action inline-flex items-center gap-2 px-3 py-2 disabled:cursor-not-allowed disabled:opacity-40";

/** The whole tape at a glance: how many clips, how long, how its energy runs, and its order. */
export default function TapeOverview({
  clips,
  seconds,
  checked,
  canUndo,
  previewBusy,
  onReorder,
  onUndo,
  onPreview,
  onOpenClip,
}: {
  clips: Clip[];
  /** Running time of a render right now, everything included. */
  seconds: number;
  checked: number;
  canUndo: boolean;
  previewBusy: boolean;
  onReorder: (clips: Clip[]) => void;
  onUndo: () => void;
  onPreview: () => void;
  onOpenClip: (clip: Clip) => void;
}) {
  const ready = clips.filter((clip) => clip.has_selection).length;
  const levels = energyLevels(clips);
  const known = levels.filter((level) => level != null).length;

  return (
    <div className="retro-panel retro-panel--labeled mb-6 p-5 pt-6">
      <span className="retro-panel__label">THE TAPE</span>
      <div className="relative z-10">
        <div className="flex flex-wrap items-end gap-x-8 gap-y-3">
          <Figure value={`${ready} / ${Math.max(GOAL, clips.length)}`} label="clips ready" />
          <Figure value={formatLength(seconds)} label="running time" />
          {checked ? <Figure value={String(checked)} label="checked by you" /> : null}
          <button
            onClick={onPreview}
            disabled={!ready || previewBusy}
            title="A quick low-res render of the opening, exactly as it will play"
            className={`${button} retro-button-secondary sm:ml-auto`}
          >
            {previewBusy ? <Spinner className="h-4 w-4" /> : <MonitorPlay className="h-4 w-4" />}
            <span className="crt-action__label type-label" data-text="PREVIEW FIRST 3 MIN">
              PREVIEW FIRST 3 MIN
            </span>
          </button>
        </div>

        {known > 1 ? (
          <div className="mt-5">
            <div className="flex h-16 items-end gap-px" role="group" aria-label="Energy of each clip in order">
              {clips.map((clip, index) => {
                const name = clip.screen_title || clip.source_title;
                const level = levels[index];
                return (
                  <button
                    key={clip.id}
                    type="button"
                    onClick={() => onOpenClip(clip)}
                    title={`${index + 1}. ${name}`}
                    aria-label={`Open clip ${index + 1}: ${name}`}
                    className="group flex h-full min-h-0 min-w-0 flex-1 items-end"
                  >
                    <span
                      className={
                        level == null
                          ? "w-full bg-phosphor-text/20"
                          : "w-full bg-phosphor/60 transition-colors group-hover:bg-magenta group-focus-visible:bg-magenta"
                      }
                      style={{ height: `${10 + (level ?? 0) * 90}%` }}
                    />
                  </button>
                );
              })}
            </div>
            <p className="type-body mt-1">Energy from the first clip to the last. Click a bar to open that clip.</p>
          </div>
        ) : null}

        {clips.length > 2 ? (
          <div className="mt-4 flex flex-wrap gap-2">
            <button onClick={() => onReorder(shuffled(clips))} className={`${button} retro-button-ghost`}>
              <Shuffle className="h-4 w-4" />
              <span className="crt-action__label type-label" data-text="SHUFFLE">
                SHUFFLE
              </span>
            </button>
            <button
              onClick={() => onReorder(buildUp(clips))}
              disabled={known < 3}
              title="Order the clips from calm to loud, in waves"
              className={`${button} retro-button-ghost`}
            >
              <TrendingUp className="h-4 w-4" />
              <span className="crt-action__label type-label" data-text="BUILD UP">
                BUILD UP
              </span>
            </button>
            {canUndo ? (
              <button onClick={onUndo} className={`${button} retro-button-ghost`}>
                <Undo2 className="h-4 w-4" />
                <span className="crt-action__label type-label" data-text="UNDO ORDER">
                  UNDO ORDER
                </span>
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
}

function formatLength(seconds: number) {
  const hours = Math.floor(seconds / 3600);
  if (!hours) return formatTime(seconds);
  return `${hours}:${formatTime(seconds - hours * 3600).padStart(5, "0")}`;
}

function Figure({ value, label }: { value: string; label: string }) {
  return (
    <div>
      <p className="type-display text-4xl leading-none text-magenta-light">{value}</p>
      <p className="type-body">{label}</p>
    </div>
  );
}
