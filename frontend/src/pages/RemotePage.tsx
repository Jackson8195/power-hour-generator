import { useEffect, useMemo, useState } from "react";
import { Pause, Play, RotateCcw, RotateCw, SkipBack, SkipForward, Tv, Volume1, Volume2, VolumeX } from "lucide-react";
import type { RenderLibraryEntry, TimelineEntry } from "../utils/types";
import { listRenderedVideos } from "../utils/api";
import { useRemoteSocket, type PlayerState, type RemoteAction } from "../utils/remote";
import { formatTime } from "../utils/time";
import StudioPage from "../components/StudioPage";

const CARD_NAMES: Record<string, string> = {
  transition: "Drink!",
  halfway: "Halfway",
  rule: "New rule",
  outro: "The end",
};

/** The phone in your hand while the tape plays on the big screen. */
export default function RemotePage() {
  const [state, setState] = useState<PlayerState | null>(null);
  const [tapes, setTapes] = useState<RenderLibraryEntry[]>([]);
  const [peek, setPeek] = useState(false);
  const { connected, send } = useRemoteSocket("remote", (message) => {
    if (message.type === "state") setState(message);
    else if (message.type === "idle") setState(null);
  });

  const renderId = state?.render_id;
  useEffect(() => {
    if (renderId) listRenderedVideos().then(setTapes).catch(() => setTapes([]));
  }, [renderId]);

  const timeline = useMemo(
    () => tapes.find((tape) => tape.render_id === renderId)?.timeline ?? [],
    [tapes, renderId]
  );

  function act(action: RemoteAction, value?: number) {
    send({ action, value: value ?? null });
  }

  if (!state) {
    return (
      <StudioPage eyebrow="PHONE REMOTE" title={connected ? "NOTHING PLAYING" : "CONNECTING..."}>
        <div className="retro-panel flex flex-col items-center px-6 py-14 text-center">
          <Tv className="h-14 w-14 text-magenta-soft/60" />
          <p className="type-body mt-6 max-w-sm">
            Open the Tape Shelf on the computer hooked up to the TV and press PLAY on a tape. This page takes over as
            its remote.
          </p>
        </div>
      </StudioPage>
    );
  }

  const at = currentIndex(timeline, state.time);
  const current = timeline[at];
  const song = current?.kind === "song" ? current : undefined;
  // "Guess it" tapes: the phone doesn't give the answer away before the screen does.
  const guessing = timeline.some((entry) => entry.reveal_at);
  const secret = Boolean(song?.reveal_at && state.time < song.reveal_at && !peek);
  const upNext = timeline.slice(at + 1).filter((entry) => entry.kind === "song").slice(0, 3);
  const big = "flex min-h-[4.5rem] flex-1 items-center justify-center";

  return (
    <StudioPage eyebrow="PHONE REMOTE" title={state.title.toUpperCase()}>
      <div className="mx-auto flex w-full max-w-xl flex-col gap-5">
        <div className="retro-panel retro-panel--labeled p-5 pt-7">
          <span className="retro-panel__label retro-panel__label--pink">NOW PLAYING</span>
          <div className="relative z-10">
            <p className="type-display text-4xl leading-tight text-magenta-light">
              {secret ? "Guess the Song" : song ? song.title : current ? CARD_NAMES[current.kind] ?? current.title : state.title}
            </p>
            {song?.artist && !secret ? <p className="type-label mt-1 text-xl text-phosphor-text">{song.artist}</p> : null}
            {secret && song?.reveal_at ? (
              <p className="type-label mt-1 text-xl text-phosphor-text">
                {Math.ceil(song.reveal_at - state.time)}s to the answer
              </p>
            ) : null}
            {song ? (
              <p className="type-body mt-1">
                Clip {song.number} of {timeline.filter((entry) => entry.kind === "song").length} ·{" "}
                {formatTime(Math.max(0, song.start + song.seconds - state.time))} to the next drink
              </p>
            ) : null}
            <input
              type="range"
              min={0}
              max={Math.max(1, state.duration)}
              step={1}
              value={state.time}
              onChange={(event) => {
                const time = Number(event.target.value);
                setState({ ...state, time });
                act("seek", time);
              }}
              aria-label="Position in the tape"
              className="mt-5 h-8 w-full accent-current text-magenta"
            />
            <div className="flex justify-between type-body type-data">
              <span>{formatTime(state.time)}</span>
              <span>{formatTime(state.duration)}</span>
            </div>
            {guessing ? (
              <button
                onClick={() => setPeek((current) => !current)}
                aria-pressed={peek}
                className="crt-action retro-button-ghost mt-3 px-3 py-2"
              >
                <span className="crt-action__label type-label" data-text={peek ? "HIDE ANSWERS" : "SHOW ANSWERS"}>
                  {peek ? "HIDE ANSWERS" : "SHOW ANSWERS"}
                </span>
              </button>
            ) : null}
          </div>
        </div>

        <div className="flex gap-3">
          <button className={`${big} retro-button-secondary`} onClick={() => act("skip", -1)} aria-label="Previous clip">
            <SkipBack className="h-7 w-7" />
          </button>
          <button
            className={`${big} retro-button-primary`}
            onClick={() => act(state.paused ? "play" : "pause")}
            aria-label={state.paused ? "Play" : "Pause"}
          >
            {state.paused ? <Play className="h-9 w-9" /> : <Pause className="h-9 w-9" />}
          </button>
          <button className={`${big} retro-button-secondary`} onClick={() => act("skip", 1)} aria-label="Next clip">
            <SkipForward className="h-7 w-7" />
          </button>
        </div>
        <div className="flex gap-3">
          <button className={`${big} retro-button-ghost gap-2`} onClick={() => act("seek", Math.max(0, state.time - 10))}>
            <RotateCcw className="h-5 w-5" /> <span className="type-label">10s</span>
          </button>
          <button className={`${big} retro-button-ghost gap-2`} onClick={() => act("seek", state.time + 10)}>
            <span className="type-label">10s</span> <RotateCw className="h-5 w-5" />
          </button>
        </div>
        <div className="flex gap-3">
          <button
            className={`${big} retro-button-ghost`}
            onClick={() => act("volume", Math.max(0, state.volume - 0.1))}
            aria-label="Volume down"
          >
            <Volume1 className="h-6 w-6" />
          </button>
          <button
            className={`${big} ${state.muted ? "retro-button-primary" : "retro-button-ghost"}`}
            onClick={() => act("mute")}
            aria-pressed={state.muted}
            aria-label="Mute"
          >
            <VolumeX className="h-6 w-6" />
          </button>
          <button
            className={`${big} retro-button-ghost`}
            onClick={() => act("volume", Math.min(1, state.volume + 0.1))}
            aria-label="Volume up"
          >
            <Volume2 className="h-6 w-6" />
          </button>
        </div>

        {upNext.length && (!guessing || peek) ? (
          <div className="retro-panel retro-panel--labeled p-5 pt-7">
            <span className="retro-panel__label">UP NEXT</span>
            <ol className="relative z-10 space-y-3">
              {upNext.map((entry) => (
                <li key={entry.number} className="flex gap-3">
                  <span className="tracklist-row__num">{String(entry.number).padStart(2, "0")}</span>
                  <span className="min-w-0">
                    <span className="type-label block truncate text-xl text-phosphor-text">{entry.title}</span>
                    {entry.artist ? <span className="type-body block truncate">{entry.artist}</span> : null}
                  </span>
                </li>
              ))}
            </ol>
          </div>
        ) : null}
      </div>
    </StudioPage>
  );
}

function currentIndex(timeline: TimelineEntry[], time: number) {
  let at = 0;
  for (let i = 0; i < timeline.length; i++) if (timeline[i].start <= time + 0.05) at = i;
  return at;
}
