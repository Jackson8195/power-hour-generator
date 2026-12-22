import { useEffect, useMemo, useRef, useState } from "react";
import clsx from "clsx";
import type { ClipAnalysis, ReplayedBin } from "../utils/types";
import { formatTime } from "../utils/time";

export type DraftRange = { start: number; end: number };

type DragMode = "start" | "end" | "window";
const TAP_PIXELS = 5;
const MIN_VIEW_SECONDS = 8;
const NO_BINS: ReplayedBin[] = [];

/**
 * Equalizer-style waveform with recommended regions and a selection window: drag its edges to
 * trim, or its middle to slide the whole window. Zooms in for exact cuts on long videos.
 * Used for clip review and for re-trimming AI transition moments.
 */
export default function WaveformRangeEditor({
  waveform,
  highlights,
  duration,
  selection,
  onSeek,
  onChange,
  playhead,
  minSelection = 0.5,
  maxSelection,
  precise = false,
  lockLength = false,
  replayed = NO_BINS,
  title = "WAVEFORM RANGE",
  hint = "Drag the pink window to slide it, or its edges to trim.",
}: {
  waveform: number[];
  highlights: ClipAnalysis["highlights"];
  duration: number;
  selection: DraftRange;
  onSeek?: (time: number) => void;
  playhead?: number | null;
  onChange: (range: DraftRange) => void;
  /** Shortest / longest selection the handles allow (seconds). */
  minSelection?: number;
  maxSelection?: number;
  /** Show tenths of a second (for short transition moments). */
  precise?: boolean;
  /** Dragging an edge moves the whole window instead of changing its length. */
  lockLength?: boolean;
  /** YouTube's "most replayed" curve, drawn over the bars. */
  replayed?: ReplayedBin[];
  title?: string;
  hint?: string;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const drag = useRef<{ mode: DragMode; x: number; origin: DraftRange; moved: boolean } | null>(null);
  const [boxWidth, setBoxWidth] = useState(0);
  // The visible stretch of the video; null = all of it.
  const [view, setView] = useState<DraftRange | null>(null);
  const from = view ? view.start : 0;
  const span = view ? view.end - view.start : duration;
  const hasSelection = selection.end > selection.start;

  useEffect(() => {
    const box = containerRef.current;
    if (!box) return;
    const observer = new ResizeObserver(([entry]) => setBoxWidth(entry.contentRect.width));
    observer.observe(box);
    return () => observer.disconnect();
  }, []);

  function showAround(center: number, seconds: number) {
    if (seconds >= duration) {
      setView(null);
      return;
    }
    const length = Math.max(MIN_VIEW_SECONDS, seconds);
    const start = Math.max(0, Math.min(center - length / 2, duration - length));
    setView({ start, end: start + length });
  }

  // Playing past the edge of a zoomed view turns the page.
  useEffect(() => {
    if (!view || playhead == null || drag.current) return;
    if (playhead > view.end || playhead < view.start) showAround(playhead + span * 0.4, span);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playhead]);

  // A selection made elsewhere (a suggestion chip, another device) is brought into view.
  useEffect(() => {
    if (!view || drag.current || !hasSelection) return;
    if (selection.end < view.start || selection.start > view.end) {
      showAround((selection.start + selection.end) / 2, Math.max(span, (selection.end - selection.start) * 1.3));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selection.start, selection.end]);

  const bars = useMemo(() => {
    const all = waveform.length ? waveform : new Array<number>(80).fill(0.15);
    const first = duration ? Math.floor((from / duration) * all.length) : 0;
    const last = duration ? Math.ceil(((from + span) / duration) * all.length) : all.length;
    const source = all.slice(first, Math.max(first + 1, last));
    const target = Math.max(24, Math.floor((boxWidth || 640) / 4));
    if (source.length <= target) return source;
    // Keep each bucket's peak so short loud moments stay visible.
    const out: number[] = [];
    for (let i = 0; i < target; i++) {
      const lo = Math.floor((i * source.length) / target);
      const hi = Math.max(lo + 1, Math.floor(((i + 1) * source.length) / target));
      out.push(Math.max(...source.slice(lo, hi)));
    }
    return out;
  }, [waveform, boxWidth, duration, from, span]);

  const percent = (time: number) => (span ? ((time - from) / span) * 100 : 0);

  const curve = useMemo(() => {
    if (!replayed.length || !span) return "";
    return replayed
      .map((bin) => {
        const x = (((bin.start + bin.end) / 2 - from) / span) * 100;
        return `${x.toFixed(2)},${(96 - bin.value * 86).toFixed(1)}`;
      })
      .join(" ");
  }, [replayed, from, span]);

  /** Move one edge, or the whole window, keeping it inside the video and the length limits. */
  function adjusted(mode: DragMode, origin: DraftRange, delta: number): DraftRange {
    const length = origin.end - origin.start;
    if (mode === "window" || lockLength) {
      const start = Math.max(0, Math.min(origin.start + delta, duration - length));
      return { start, end: start + length };
    }
    if (mode === "start") {
      const floor = maxSelection ? Math.max(0, origin.end - maxSelection) : 0;
      return { start: Math.max(floor, Math.min(origin.start + delta, origin.end - minSelection)), end: origin.end };
    }
    const ceiling = maxSelection ? Math.min(duration, origin.start + maxSelection) : duration;
    return { start: origin.start, end: Math.min(ceiling, Math.max(origin.end + delta, origin.start + minSelection)) };
  }

  function timeAt(clientX: number) {
    const rect = containerRef.current!.getBoundingClientRect();
    return Math.max(0, Math.min(duration, from + ((clientX - rect.left) / rect.width) * span));
  }

  // The window listeners below stay attached while these change on every render.
  const latest = useRef({ adjusted, onChange, tap: (_x: number) => {} });
  latest.current = { adjusted, onChange, tap: (x) => onSeek?.(timeAt(x)) };

  useEffect(() => {
    function handlePointerMove(event: PointerEvent) {
      const current = drag.current;
      if (!current || !containerRef.current || !duration) return;
      const pixels = event.clientX - current.x;
      if (!current.moved && Math.abs(pixels) < TAP_PIXELS) return;
      current.moved = true;
      const delta = (pixels / containerRef.current.clientWidth) * span;
      latest.current.onChange(latest.current.adjusted(current.mode, current.origin, delta));
    }
    function stopDragging(event: PointerEvent) {
      const current = drag.current;
      drag.current = null;
      // A tap on the window that never became a drag is a seek, like anywhere else.
      if (current && !current.moved && current.mode === "window" && event.type === "pointerup") {
        latest.current.tap(event.clientX);
      }
    }
    window.addEventListener("pointermove", handlePointerMove);
    window.addEventListener("pointerup", stopDragging);
    window.addEventListener("pointercancel", stopDragging);
    return () => {
      window.removeEventListener("pointermove", handlePointerMove);
      window.removeEventListener("pointerup", stopDragging);
      window.removeEventListener("pointercancel", stopDragging);
    };
  }, [duration, span]);

  function startDrag(event: React.PointerEvent, mode: DragMode) {
    event.stopPropagation();
    drag.current = { mode, x: event.clientX, origin: selection, moved: false };
  }

  function nudge(event: React.KeyboardEvent, mode: DragMode) {
    const step = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
    if (!step) return;
    event.preventDefault();
    event.stopPropagation();
    onChange(adjusted(mode, selection, step * (event.shiftKey ? 1 : 0.1)));
  }

  function renderHandle(mode: "start" | "end") {
    const at = percent(selection[mode]);
    if (at < -1 || at > 101) return null;
    return (
      <button
        type="button"
        onPointerDown={(event) => startDrag(event, mode)}
        onClick={(event) => event.stopPropagation()}
        onKeyDown={(event) => nudge(event, mode)}
        className="group absolute inset-y-0 z-20 flex w-11 -translate-x-1/2 cursor-ew-resize touch-none justify-center"
        style={{ left: `${at}%` }}
        aria-label={`Selection ${mode}, ${formatTime(selection[mode], true)}. Arrow keys move it a tenth of a second, with Shift a second`}
      >
        <span className="h-full w-3.5 border border-magenta-pale/70 bg-magenta-soft shadow-[0_0_18px_rgba(255,119,194,0.55)] group-focus-visible:bg-white group-active:w-4" />
      </button>
    );
  }

  const zoomButton =
    "min-h-[2.25rem] min-w-[2.5rem] border border-phosphor/25 px-2 font-retro text-lg leading-none text-phosphor-text hover:border-phosphor/60 disabled:opacity-35";
  const center = hasSelection ? (selection.start + selection.end) / 2 : (playhead ?? duration / 2);

  return (
    <div className="border border-phosphor/12 bg-gradient-to-b from-[#08131b] to-[#050c12] px-3 py-5">
      <div className="mb-4 flex items-start justify-between gap-3">
        <div>
          <p className="font-retro text-lg tracking-[0.18em] text-zinc-200">{title}</p>
          <p className="type-body">{hint}</p>
        </div>
        <div className="retro-chip retro-chip--pink shrink-0 text-base">
          {formatTime(Math.max(selection.end - selection.start, 0), precise)}
        </div>
      </div>

      {/* Bar-strip wrapper: containerRef and every overlay share this exact box so
          percentage-based positions line up pixel-for-pixel with the rendered bars. */}
      <div className="overflow-x-clip">
        <div
          ref={containerRef}
          className={clsx("relative h-28", onSeek && "cursor-pointer")}
          onClick={(event) => duration && onSeek?.(timeAt(event.clientX))}
          title={onSeek ? "Click to seek video" : undefined}
        >
          <div className="absolute inset-0">
            {highlights.map((highlight) => (
              <div
                key={`${highlight.start}-${highlight.end}`}
                className="absolute inset-y-0 bg-phosphor/10 transition-colors hover:bg-phosphor/20"
                style={{
                  left: `${percent(highlight.start)}%`,
                  width: `${span ? ((highlight.end - highlight.start) / span) * 100 : 0}%`,
                }}
                title={`${highlight.label}: click to play from ${formatTime(highlight.start)}`}
                onClick={(event) => {
                  event.stopPropagation();
                  onSeek?.(highlight.start);
                }}
              />
            ))}
          </div>

          <div className="pointer-events-none absolute inset-0 flex items-end gap-px sm:gap-[2px]">
            {bars.map((bar, index) => (
              <div key={index} className="flex-1 bg-phosphor-text/75" style={{ height: `${Math.max(bar * 100, 8)}%` }} />
            ))}
          </div>

          {curve ? (
            <svg
              className="pointer-events-none absolute inset-0 h-full w-full overflow-hidden"
              viewBox="0 0 100 100"
              preserveAspectRatio="none"
              aria-hidden
            >
              <polyline points={curve} fill="none" stroke="#ffd166" strokeWidth={2} vectorEffect="non-scaling-stroke" />
            </svg>
          ) : null}

          {duration > 0 && hasSelection ? (
            <>
              <div
                role="group"
                tabIndex={0}
                aria-label="Selected range. Arrow keys slide it"
                onPointerDown={(event) => startDrag(event, "window")}
                onClick={(event) => event.stopPropagation()}
                onKeyDown={(event) => nudge(event, "window")}
                className="absolute inset-y-0 z-10 cursor-grab touch-none border border-magenta-soft/75 bg-magenta/20 focus-visible:border-white active:cursor-grabbing"
                style={{
                  left: `${percent(selection.start)}%`,
                  width: `${((selection.end - selection.start) / span) * 100}%`,
                }}
              />
              {renderHandle("start")}
              {renderHandle("end")}
            </>
          ) : null}

          {duration > 0 && playhead != null && playhead >= from && playhead <= from + span ? (
            <div className="waveform-playhead" style={{ left: `${percent(playhead)}%` }} />
          ) : null}
        </div>
      </div>

      <div className="mt-3 flex items-center justify-between gap-3 type-body">
        <span className="type-data">{formatTime(from)}</span>
        {curve ? <span className="text-center !text-[#ffd166]">Yellow line: most replayed on YouTube</span> : null}
        <span className="type-data">{formatTime(from + span)}</span>
      </div>

      {duration > MIN_VIEW_SECONDS * 2 ? (
        <div className="mt-3 flex items-center gap-2">
          <button type="button" className={zoomButton} onClick={() => showAround(center, span * 2)} disabled={!view} aria-label="Zoom out">
            −
          </button>
          <button
            type="button"
            className={zoomButton}
            onClick={() => showAround(center, span / 2)}
            disabled={span <= MIN_VIEW_SECONDS}
            aria-label="Zoom in"
          >
            +
          </button>
          <input
            type="range"
            min={0}
            max={Math.max(0, duration - span)}
            step={0.5}
            value={from}
            disabled={!view}
            onChange={(event) => {
              const start = Number(event.target.value);
              setView({ start, end: start + span });
            }}
            aria-label="Scroll the zoomed waveform"
            className="min-w-0 flex-1 accent-current text-phosphor disabled:opacity-25"
          />
          <button
            type="button"
            className={zoomButton}
            disabled={!hasSelection}
            onClick={() => showAround(center, (selection.end - selection.start) * 1.3)}
          >
            FIT
          </button>
          <button type="button" className={zoomButton} disabled={!view} onClick={() => setView(null)}>
            ALL
          </button>
        </div>
      ) : null}
    </div>
  );
}
