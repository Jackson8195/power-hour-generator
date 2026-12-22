import { useEffect, useRef, useState } from "react";
import { useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import clsx from "clsx";
import {
  Check,
  CheckCircle2,
  ChevronDown,
  GripVertical,
  MonitorPlay,
  Play,
  Repeat,
  RotateCcw,
  Scissors,
  Search,
  Sparkles,
  Trash2,
} from "lucide-react";
import type { Clip, ClipAnalysis } from "../utils/types";
import { formatTime } from "../utils/time";
import SegmentedControl from "./SegmentedControl";
import Spinner from "./Spinner";
import WaveformRangeEditor, { type DraftRange } from "./WaveformRangeEditor";

export type SaveState = "saving" | "saved" | "error";

const LOW_RES_HEIGHT = 480;
const STANDARD_SECONDS = 60;
const retro =
  "crt-action inline-flex items-center gap-2 px-3 py-2 font-retro text-lg tracking-[0.16em] disabled:cursor-not-allowed disabled:opacity-40";
const small =
  "min-h-[2.25rem] border border-phosphor/20 px-2.5 font-mono text-sm text-phosphor-text/85 hover:border-phosphor/50 disabled:opacity-40";

/** A clip is trimmed once its media is the cut file rather than the full download. */
export function isTrimmed(clip: Clip) {
  return clip.preview_url.includes("/media/clips/");
}

export default function ClipReviewCard({
  clip,
  index,
  expanded,
  checked,
  analysis,
  draft,
  loadingAnalysis,
  saveState,
  committing,
  notice,
  previewBusy,
  onExpand,
  onDelete,
  onRetry,
  onReplace,
  onCommit,
  onDraftChange,
  onTitleChange,
  onKindChange,
  onPreviewJoin,
  onApprove,
}: {
  clip: Clip;
  index: number;
  expanded: boolean;
  /** Marked as checked with OK, NEXT. */
  checked: boolean;
  analysis?: ClipAnalysis;
  draft?: DraftRange;
  loadingAnalysis: boolean;
  saveState?: SaveState;
  committing: boolean;
  notice: string;
  previewBusy: boolean;
  onExpand: () => void;
  onDelete: () => void;
  onRetry: () => void;
  onReplace: () => void;
  onCommit: () => void;
  onDraftChange: (range: DraftRange) => void;
  onTitleChange: (title: string, artist: string) => void;
  onKindChange: (kind: Clip["kind"]) => void;
  onPreviewJoin: () => void;
  onApprove: () => void;
}) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id: clip.id });
  const rootRef = useRef<HTMLDivElement | null>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const [playhead, setPlayhead] = useState<number | null>(null);
  const [loop, setLoop] = useState(true);
  const [lockLength, setLockLength] = useState(false);
  const trimmed = isTrimmed(clip);
  const selection = draft ?? { start: clip.start_time, end: clip.end_time };
  const length = selection.end - selection.start;
  const valid = length > 0;
  const duration = analysis?.duration || clip.duration || 0;

  // Read by the playback loop without restarting it on every drag.
  const live = useRef({ selection, loop });
  live.current = { selection, loop };

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !expanded) return;
    let frame = 0;
    let last = video.currentTime;
    const tick = () => {
      const now = video.currentTime;
      const { selection: range, loop: looping } = live.current;
      // Loop only when playback runs across the end; seeking past it is left alone.
      if (looping && range.end > range.start && last < range.end && now >= range.end && now - last < 1) {
        video.currentTime = range.start;
      }
      last = video.currentTime;
      setPlayhead(last);
      if (!video.paused && !video.ended) frame = window.requestAnimationFrame(tick);
    };
    const start = () => {
      window.cancelAnimationFrame(frame);
      last = video.currentTime;
      frame = window.requestAnimationFrame(tick);
    };
    const update = () => {
      last = video.currentTime;
      setPlayhead(last);
    };
    video.addEventListener("play", start);
    video.addEventListener("seeked", update);
    video.addEventListener("loadedmetadata", update);
    return () => {
      window.cancelAnimationFrame(frame);
      video.removeEventListener("play", start);
      video.removeEventListener("seeked", update);
      video.removeEventListener("loadedmetadata", update);
    };
  }, [expanded, loadingAnalysis, clip.preview_url]);

  // Opened by OK, NEXT or the energy bars: bring it under the pinned header.
  useEffect(() => {
    if (expanded) rootRef.current?.scrollIntoView({ block: "start" });
  }, [expanded]);

  function seek(time: number) {
    if (!videoRef.current) return;
    videoRef.current.currentTime = time;
    void videoRef.current.play().catch(() => {});
  }

  function togglePlay() {
    const video = videoRef.current;
    if (!video) return;
    if (!video.paused) video.pause();
    else if (valid && (video.currentTime < selection.start || video.currentTime >= selection.end)) seek(selection.start);
    else void video.play().catch(() => {});
  }

  /** Move an edge by ``by`` seconds and play the cut that moved. */
  function nudge(edge: "start" | "end", by: number) {
    const next = { ...selection };
    if (lockLength) {
      next.start = Math.max(0, Math.min(selection.start + by, duration - length));
      next.end = next.start + length;
    } else if (edge === "start") {
      next.start = Math.max(0, Math.min(selection.start + by, selection.end - 0.5));
    } else {
      next.end = Math.min(duration, Math.max(selection.end + by, selection.start + 0.5));
    }
    onDraftChange(next);
    seek(edge === "start" ? next.start : Math.max(next.start, next.end - 3));
  }

  function setMinute(from: number) {
    const start = Math.max(0, Math.min(from, duration - STANDARD_SECONDS));
    onDraftChange({ start, end: Math.min(duration, start + STANDARD_SECONDS) });
    seek(start);
  }

  function handleKeys(event: React.KeyboardEvent) {
    if ((event.target as HTMLElement).closest("input, button, video, a")) return;
    if (event.key === " ") {
      event.preventDefault();
      togglePlay();
    } else if (event.key === "Enter" && valid) {
      event.preventDefault();
      onApprove();
    }
  }

  const statusCopy = {
    pending: "Waiting to download",
    downloading: "Downloading source video",
    analyzing: "Building waveform and recommendations",
    ready: checked ? "Checked" : clip.has_selection ? "Selection saved" : "Ready for review",
    error: "Something failed",
  }[clip.status];
  const lowRes = Boolean(clip.source_height && clip.source_height < LOW_RES_HEIGHT);
  const range = `${formatTime(clip.start_time)}–${formatTime(clip.end_time)}`;
  const openLabel = trimmed ? "PLAY / ADJUST" : clip.has_selection ? "EDIT REVIEW" : "OPEN REVIEW";

  return (
    <div
      ref={(node) => {
        setNodeRef(node);
        rootRef.current = node;
      }}
      style={{ transform: CSS.Transform.toString(transform), transition }}
      className={clsx(
        "tracklist-row scroll-mt-24 flex-col !items-stretch gap-0 p-0 md:scroll-mt-60",
        trimmed && "tracklist-row--locked",
        isDragging && "opacity-50"
      )}
    >
      <div className="flex flex-wrap items-center gap-3 p-3 sm:flex-nowrap sm:p-4">
        <button
          {...attributes}
          {...listeners}
          className="-m-2 shrink-0 cursor-grab touch-none p-2 text-phosphor-text/50 hover:text-phosphor-text/80 active:cursor-grabbing"
          aria-label="Drag to reorder"
          tabIndex={-1}
        >
          <GripVertical className="h-5 w-5" />
        </button>
        <span className="tracklist-row__num">{String(index + 1).padStart(2, "0")}</span>

        {clip.source_thumbnail ? (
          <img
            src={clip.source_thumbnail}
            alt=""
            className="hidden h-14 w-24 shrink-0 object-cover ring-1 ring-phosphor/10 sm:block"
          />
        ) : (
          <div className="hidden h-14 w-24 shrink-0 items-center justify-center bg-crt-panel sm:flex">
            <Play className="h-4 w-4 text-phosphor-text/50" />
          </div>
        )}

        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <p className="max-w-full font-retro text-lg tracking-[0.12em] text-magenta-text max-sm:line-clamp-2 sm:truncate">
              {clip.source_title}
            </p>
            {checked ? (
              <span className="retro-chip retro-chip--ok">
                <Check className="h-3 w-3" /> OK
              </span>
            ) : null}
            {trimmed ? (
              <span className="retro-chip retro-chip--ok">
                <CheckCircle2 className="h-3 w-3" /> Clipped
              </span>
            ) : null}
            {lowRes ? (
              <span className="retro-chip retro-chip--pink" title="This upload is low resolution and will look soft on a TV">
                LOW RES {clip.source_height}p
              </span>
            ) : null}
            {clip.file_missing ? <span className="retro-chip retro-chip--error">⚠ File Missing</span> : null}
          </div>
          <div className="flex flex-wrap items-center gap-2 font-mono text-sm uppercase tracking-[0.14em] text-phosphor-text/70">
            <span>{clip.source_artist}</span>
            {clip.bpm ? <span>· {Math.round(clip.bpm)} BPM</span> : null}
            <span>· {statusCopy}</span>
          </div>
        </div>

        {clip.has_selection ? (
          <>
            <span className="tracklist-row__leader hidden sm:block" />
            <span className="tracklist-row__time max-sm:hidden">{range}</span>
          </>
        ) : null}

        <div className="flex items-center gap-2 max-sm:w-full max-sm:justify-end">
          {clip.has_selection ? <span className="tracklist-row__time mr-auto sm:hidden">{range}</span> : null}
          {clip.status === "error" || clip.file_missing ? (
            <button onClick={onRetry} className={`${retro} retro-button-primary`}>
              <RotateCcw className="h-4 w-4" />
              <span className="crt-action__label" data-text="RETRY">
                RETRY
              </span>
            </button>
          ) : clip.status === "ready" ? (
            <button onClick={onExpand} aria-expanded={expanded} className={`${retro} retro-button-secondary`}>
              <ChevronDown className={clsx("h-4 w-4 transition-transform", expanded && "rotate-180")} />
              <span className="crt-action__label" data-text={openLabel}>
                {openLabel}
              </span>
            </button>
          ) : null}
          <button
            onClick={onDelete}
            className="icon-button icon-button--danger shrink-0"
            aria-label={`Remove ${clip.source_title}`}
            title="Remove clip"
          >
            <Trash2 className="h-4 w-4" />
          </button>
        </div>
      </div>

      {clip.status === "error" ? (
        <div className="flex flex-wrap items-center gap-3 px-4 pb-4">
          <p className="type-body min-w-0 flex-1 !text-status-warn">
            {clip.error_message || "The download or analysis failed."}
          </p>
          <button onClick={onReplace} className={`${retro} retro-button-ghost`}>
            <Search className="h-4 w-4" />
            <span className="crt-action__label" data-text="FIND ANOTHER">
              FIND ANOTHER
            </span>
          </button>
        </div>
      ) : clip.status !== "ready" ? (
        <p className="px-4 pb-4 type-body">{statusCopy}</p>
      ) : !expanded && !clip.has_selection ? (
        <p className="px-4 pb-4 type-body">
          Analysis is ready. Click Open Review to see the waveform and choose a range.
        </p>
      ) : null}

      {expanded && clip.status === "ready" ? (
        <div className="retro-tray" onKeyDown={handleKeys}>
          {loadingAnalysis ? (
            <div className="flex h-56 items-center justify-center text-phosphor-text/60">
              <Spinner className="mr-2 h-4 w-4" />
              Loading analysis...
            </div>
          ) : (
            <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[1.05fr_0.95fr]">
              <div className="space-y-3">
                {trimmed ? (
                  <p className="type-body">
                    This clip is trimmed.{" "}
                    {duration > length + 0.5 ? "A little footage either side was kept, so you can still move the edges." : ""}
                  </p>
                ) : null}
                {clip.preview_url ? (
                  <video
                    key={clip.preview_url}
                    ref={videoRef}
                    src={clip.preview_url}
                    controls
                    playsInline
                    preload="metadata"
                    onLoadedMetadata={(event) => {
                      if (valid) event.currentTarget.currentTime = selection.start;
                    }}
                    className="w-full rounded-bezel border border-phosphor/12 bg-black"
                  />
                ) : null}
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => seek(selection.start)}
                    disabled={!valid}
                    className={`${retro} retro-button-secondary`}
                  >
                    <Play className="h-3.5 w-3.5" />
                    <span className="crt-action__label" data-text="PLAY RANGE">
                      PLAY RANGE
                    </span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setLoop((current) => !current)}
                    aria-pressed={loop}
                    title="Repeat the selected range"
                    className={`${retro} ${loop ? "retro-button-primary" : "retro-button-ghost"}`}
                  >
                    <Repeat className="h-3.5 w-3.5" />
                    <span className="crt-action__label" data-text="LOOP">
                      LOOP
                    </span>
                  </button>
                  <button
                    type="button"
                    onClick={onPreviewJoin}
                    disabled={!clip.has_selection || previewBusy}
                    title="See the end of this clip run into the next one"
                    className={`${retro} retro-button-secondary`}
                  >
                    {previewBusy ? <Spinner className="h-3.5 w-3.5" /> : <MonitorPlay className="h-3.5 w-3.5" />}
                    <span className="crt-action__label" data-text="PREVIEW JOIN">
                      PREVIEW JOIN
                    </span>
                  </button>
                </div>
                <ScreenTitle clip={clip} onSave={onTitleChange} />
                <div className="flex flex-wrap items-center gap-3">
                  <SegmentedControl
                    label="What this clip is"
                    value={clip.kind}
                    onChange={onKindChange}
                    options={[
                      { value: "song", label: "SONG" },
                      { value: "clip", label: "VIDEO" },
                    ]}
                    className="w-44"
                  />
                  <span className="type-body">Only songs join in &quot;Guess it&quot;.</span>
                </div>
                {lowRes ? (
                  <div className="osd-notice osd-notice--warn">
                    <p className="osd-notice__title">ONLY {clip.source_height}p</p>
                    <p className="type-body mt-1 !text-inherit">
                      It will look soft on a TV. There may be a sharper upload.
                    </p>
                    <button onClick={onReplace} className={`${retro} retro-button-secondary mt-2`}>
                      <Search className="h-4 w-4" />
                      <span className="crt-action__label" data-text="FIND A BETTER ONE">
                        FIND A BETTER ONE
                      </span>
                    </button>
                  </div>
                ) : null}
              </div>

              <div className="space-y-4">
                <WaveformRangeEditor
                  waveform={analysis?.waveform ?? []}
                  highlights={analysis?.highlights ?? []}
                  replayed={analysis?.replayed}
                  duration={duration}
                  selection={selection}
                  onSeek={seek}
                  playhead={playhead}
                  onChange={onDraftChange}
                  lockLength={lockLength}
                />

                <div className="flex flex-wrap gap-x-6 gap-y-3">
                  {(["start", "end"] as const).map((edge) => (
                    <div key={edge}>
                      <p className="type-body mb-1">
                        {edge === "start" ? "Start" : "End"}{" "}
                        <span className="type-data text-zinc-200">{formatTime(selection[edge], true)}</span>
                      </p>
                      <div className="flex gap-1">
                        {[-1, -0.1, 0.1, 1].map((by) => (
                          <button
                            key={by}
                            type="button"
                            disabled={!valid}
                            onClick={() => nudge(edge, by)}
                            className={small}
                            aria-label={`Move the ${edge} ${Math.abs(by)} seconds ${by > 0 ? "later" : "earlier"}`}
                          >
                            {by > 0 ? "+" : "−"}
                            {Math.abs(by)}
                          </button>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <button type="button" className={small} disabled={!duration} onClick={() => setMinute(playhead ?? 0)}>
                    60s FROM PLAYHEAD
                  </button>
                  {valid && Math.abs(length - STANDARD_SECONDS) > 0.05 && duration > STANDARD_SECONDS ? (
                    <button type="button" className={small} onClick={() => setMinute(selection.start)}>
                      MAKE IT 60s
                    </button>
                  ) : null}
                  <label className="inline-flex min-h-[2.25rem] cursor-pointer items-center gap-2 type-body">
                    <input
                      type="checkbox"
                      checked={lockLength}
                      onChange={(event) => setLockLength(event.target.checked)}
                      className="h-4 w-4 accent-[#ff2b9d]"
                    />
                    Keep this length
                  </label>
                </div>

                {analysis?.highlights?.length ? (
                  <div className="flex flex-wrap items-center gap-2">
                    <Sparkles className="h-4 w-4 text-phosphor-text/70" aria-hidden />
                    {analysis.highlights.map((highlight) => (
                      <button
                        key={`${highlight.start}-${highlight.end}`}
                        onClick={() => {
                          onDraftChange({ start: highlight.start, end: highlight.end });
                          seek(highlight.start);
                        }}
                        className="retro-chip retro-chip--info transition-colors hover:border-magenta/40 hover:text-magenta-pale"
                      >
                        {highlight.label}: {formatTime(highlight.start)} to {formatTime(highlight.end)}
                      </button>
                    ))}
                  </div>
                ) : null}

                <div className="flex flex-wrap items-center gap-2">
                  <button onClick={onApprove} disabled={!valid} className={`${retro} retro-button-primary`}>
                    <Check className="h-4 w-4" />
                    <span className="crt-action__label" data-text="OK, NEXT">
                      OK, NEXT
                    </span>
                  </button>
                  {!trimmed ? (
                    <button
                      onClick={onCommit}
                      disabled={!valid || committing}
                      className={`${retro} retro-button-warn`}
                    >
                      {committing ? <Spinner className="h-3.5 w-3.5" /> : <Scissors className="h-3.5 w-3.5" />}
                      <span className="crt-action__label" data-text="TRIM AND DISCARD FULL VIDEO">
                        TRIM AND DISCARD FULL VIDEO
                      </span>
                    </button>
                  ) : null}
                  <span className="type-body" role="status">
                    {!clip.has_selection && valid && !saveState ? "Suggested range. OK, NEXT keeps it." : ""}
                    {saveState === "saving" ? "Saving…" : saveState === "saved" ? "Saved" : saveState === "error" ? "Not saved" : ""}
                  </span>
                </div>

                {notice ? (
                  <div className="osd-notice osd-notice--warn" role="alert">
                    <p className="osd-notice__title">CHECK THIS CLIP</p>
                    <p className="type-body mt-1 !text-inherit">{notice}</p>
                  </div>
                ) : null}

                <p className="type-body">
                  Changes save by themselves.
                  {trimmed ? "" : " Trimming now is optional: it frees up disk space before the render does."}
                  <span className="hidden lg:inline"> Arrow keys nudge a focused edge or window; Space plays it.</span>
                </p>
              </div>
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}

/** The "now playing" text this clip gets in the video. */
function ScreenTitle({ clip, onSave }: { clip: Clip; onSave: (title: string, artist: string) => void }) {
  const [title, setTitle] = useState(clip.screen_title);
  const [artist, setArtist] = useState(clip.screen_artist);
  useEffect(() => {
    setTitle(clip.screen_title);
    setArtist(clip.screen_artist);
  }, [clip.screen_title, clip.screen_artist]);

  function save() {
    if (title !== clip.screen_title || artist !== clip.screen_artist) onSave(title.trim(), artist.trim());
  }

  const fields = [
    { label: "On-screen title", value: title, set: setTitle },
    { label: "Artist or show (optional)", value: artist, set: setArtist },
  ];
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-2 sm:grid-cols-2">
      {fields.map((field) => (
        <label key={field.label}>
          <span className="type-body">{field.label}</span>
          <input
            value={field.value}
            maxLength={60}
            onChange={(event) => field.set(event.target.value)}
            onBlur={save}
            onKeyDown={(event) => event.key === "Enter" && event.currentTarget.blur()}
            className="retro-input mt-1 w-full px-3 py-2 font-mono text-sm"
          />
        </label>
      ))}
    </div>
  );
}
