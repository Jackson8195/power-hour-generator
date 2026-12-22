import type { Clip } from "./types";

const TEMPO_SHARE = 0.3;

/** 0-1 energy per clip, relative to this tape (loudness plus some tempo); null when unknown. */
export function energyLevels(clips: Clip[]): (number | null)[] {
  const scale = (values: (number | null)[]) => {
    const known = values.filter((v): v is number => v != null && v > 0);
    const low = Math.min(...known);
    const range = Math.max(...known) - low;
    return values.map((v) => (v != null && v > 0 ? (range ? (v - low) / range : 0.5) : null));
  };
  const loud = scale(clips.map((clip) => clip.energy));
  const tempo = scale(clips.map((clip) => clip.bpm));
  return clips.map((_, i) => {
    const energy = loud[i];
    if (energy == null) return null;
    return (1 - TEMPO_SHARE) * energy + TEMPO_SHARE * (tempo[i] ?? energy);
  });
}

/** Random order without the same artist (or two cuts of one video) back to back where avoidable. */
export function shuffled(clips: Clip[]): Clip[] {
  const pool = [...clips];
  for (let i = pool.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [pool[i], pool[j]] = [pool[j], pool[i]];
  }
  const clash = (a: Clip | undefined, b: Clip) =>
    Boolean(
      a &&
        ((b.youtube_id && a.youtube_id === b.youtube_id) || (b.screen_artist && a.screen_artist === b.screen_artist))
    );
  const out: Clip[] = [];
  while (pool.length) {
    const next = pool.findIndex((clip) => !clash(out[out.length - 1], clip));
    out.push(pool.splice(Math.max(0, next), 1)[0]);
  }
  return out;
}

/** Calm to loud, with a breather at the end of every five so it climbs in waves. */
export function buildUp(clips: Clip[]): Clip[] {
  const levels = energyLevels(clips);
  const sorted = clips
    .map((clip, i) => ({ clip, level: levels[i] ?? 0.5 }))
    .sort((a, b) => a.level - b.level)
    .map((item) => item.clip);
  const out: Clip[] = [];
  for (let i = 0; i < sorted.length; i += 5) {
    const [calmest, ...rest] = sorted.slice(i, i + 5);
    // The last group just climbs, so the finale is the loudest clip of all.
    out.push(...(i + 5 >= sorted.length ? [calmest, ...rest] : [...rest, calmest]));
  }
  return out;
}
