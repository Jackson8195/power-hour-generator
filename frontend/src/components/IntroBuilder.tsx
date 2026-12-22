import { useEffect, useRef, useState } from "react";
import { Clapperboard, Trash2, Wand2 } from "lucide-react";
import clsx from "clsx";
import Spinner from "./Spinner";
import SegmentedControl from "./SegmentedControl";
import { useConfirm } from "./ConfirmDialog";
import type { Intro, IntroCatalog, IntroSettings } from "../utils/types";
import { deleteIntro, getIntro, getIntroCatalog, saveIntro, setIntroEnabled } from "../utils/api";

interface IntroBuilderProps {
  projectId: number;
  /** Used as the title when the user leaves it blank. */
  projectName: string;
  /** Fired whenever the intro changes (built, edited, switched, removed). */
  onIntroChange?: (intro: Intro | null) => void;
}

const ON_OFF: { value: "on" | "off"; label: string }[] = [
  { value: "on", label: "ON" },
  { value: "off", label: "OFF" },
];

function settingsOf(intro: Intro): IntroSettings {
  return {
    title: intro.title,
    subtitle: intro.subtitle,
    text_color: intro.text_color,
    sound: intro.sound,
    hit_text: intro.hit_text,
    duration: intro.duration,
  };
}

/**
 * The intro title card that opens the power hour: a title (and tagline) held on the CRT card,
 * a corner 3·2·1 into song 1 and a call word on the cue. Built on the server; this edits it,
 * previews it, switches it on/off for renders and removes it.
 */
export default function IntroBuilder({ projectId, projectName, onIntroChange }: IntroBuilderProps) {
  const confirm = useConfirm();
  const [catalog, setCatalog] = useState<IntroCatalog | null>(null);
  const [intro, setIntro] = useState<Intro | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<IntroSettings | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const notifyRef = useRef(onIntroChange);
  notifyRef.current = onIntroChange;
  function applyIntro(next: Intro | null) {
    setIntro(next);
    notifyRef.current?.(next);
  }

  useEffect(() => {
    let cancelled = false;
    Promise.all([getIntroCatalog(), getIntro(projectId)])
      .then(([cat, current]) => {
        if (cancelled) return;
        setCatalog(cat);
        applyIntro(current);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Couldn't load the intro");
      })
      .finally(() => {
        if (!cancelled) setLoaded(true);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  // Building happens on the server: poll until it lands.
  useEffect(() => {
    if (intro?.status !== "building") return;
    const timer = window.setInterval(() => {
      getIntro(projectId).then(applyIntro).catch(() => {});
    }, 1500);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [intro?.status, projectId]);

  function startEditing() {
    if (!catalog) return;
    setDraft(
      intro
        ? settingsOf(intro)
        : {
            title: projectName,
            subtitle: catalog.default_subtitle,
            text_color: catalog.default_color,
            sound: catalog.default_sound,
            hit_text: catalog.default_word,
            duration: catalog.default_seconds,
          }
    );
    setError(null);
    setEditing(true);
  }

  async function handleBuild() {
    if (!draft) return;
    setSaving(true);
    setError(null);
    try {
      applyIntro(await saveIntro(projectId, draft));
      setEditing(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Build failed");
    } finally {
      setSaving(false);
    }
  }

  async function handleToggle(value: "on" | "off") {
    if (!intro) return;
    setError(null);
    try {
      applyIntro(await setIntroEnabled(projectId, value === "on"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't switch the intro");
    }
  }

  async function handleDelete() {
    const ok = await confirm({
      title: "REMOVE INTRO?",
      body: "The intro title card will be deleted. Renders will start straight on the first video until you build a new one.",
      confirmLabel: "REMOVE",
      tone: "danger",
    });
    if (!ok) return;
    try {
      await deleteIntro(projectId);
      applyIntro(null);
      setEditing(false);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Remove failed");
    }
  }

  const building = intro?.status === "building";
  const update = (patch: Partial<IntroSettings>) => setDraft((d) => (d ? { ...d, ...patch } : d));

  return (
    <div className="retro-panel retro-panel--labeled mb-6 p-5 pt-6">
      <span className="retro-panel__label">INTRO</span>
      <div className="relative z-10">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <Clapperboard className="h-4 w-4 text-magenta-soft" />
            {intro?.status === "ready" && (
              <span className="retro-chip retro-chip--ok">READY · {intro.duration.toFixed(1)}s</span>
            )}
            {building && (
              <span className="retro-chip retro-chip--info">
                <Spinner className="h-3 w-3" /> BUILDING
              </span>
            )}
            {intro?.status === "error" && <span className="retro-chip retro-chip--error">ERROR</span>}
            {intro?.origin === "ai" && <span className="retro-chip retro-chip--info">AI DRAFT</span>}
          </div>
          <div className="flex items-center gap-2">
            {intro && (
              <SegmentedControl
                label="Play the intro in renders"
                options={ON_OFF}
                value={intro.enabled ? "on" : "off"}
                onChange={handleToggle}
                className="w-[8.5rem]"
              />
            )}
            {intro && !building && (
              <button
                onClick={handleDelete}
                className="icon-button icon-button--danger"
                title="Remove intro"
                aria-label="Remove intro"
              >
                <Trash2 className="h-4 w-4" />
              </button>
            )}
            <button
              onClick={() => (editing ? setEditing(false) : startEditing())}
              disabled={!catalog || building}
              className="crt-action retro-button-secondary inline-flex items-center gap-2 px-3 py-2 font-retro text-lg tracking-[0.16em] disabled:cursor-not-allowed disabled:opacity-40"
            >
              <span className="crt-action__label" data-text={editing ? "CANCEL" : intro ? "EDIT" : "CREATE"}>
                {editing ? "CANCEL" : intro ? "EDIT" : "CREATE"}
              </span>
            </button>
          </div>
        </div>

        {!editing && loaded && !intro && (
          <p className="mt-3 type-body">No intro: the power hour starts straight on the first video.</p>
        )}

        {!editing && intro && (
          <div className="mt-4 grid grid-cols-[minmax(0,1fr)] gap-4 sm:grid-cols-[minmax(0,24rem)_minmax(0,1fr)]">
            {intro.status === "ready" && intro.preview_url ? (
              <video
                playsInline
                controls
                src={intro.preview_url}
                className="w-full rounded-bezel border border-phosphor/12 bg-black"
              />
            ) : null}
            <div className="min-w-0 space-y-1">
              <p className="type-display truncate text-3xl text-phosphor-text">{intro.title}</p>
              {intro.subtitle && <p className="type-body truncate">{intro.subtitle}</p>}
              <p className="type-body">
                {intro.hit_text ? (
                  <>
                    Ends with <span className="text-magenta-text">&quot;{intro.hit_text}&quot;</span>
                    {intro.sound ? ` on the ${intro.sound} cue` : ""}.
                  </>
                ) : (
                  "Counts 3·2·1 and cuts straight to the first video."
                )}
                {intro.enabled ? "" : " Switched off: renders skip it."}
              </p>
              {intro.origin === "ai" && (
                <p className="type-body">The AI wrote this title from your prompt. EDIT it to make it yours.</p>
              )}
              {intro.status === "error" && intro.error_message && (
                <p className="font-mono text-sm uppercase tracking-[0.14em] text-red-400">{intro.error_message}</p>
              )}
            </div>
          </div>
        )}

        {editing && draft && catalog && (
          <div className="mt-5 grid grid-cols-[minmax(0,1fr)] gap-4 sm:grid-cols-2">
            <label className="flex flex-col gap-1">
              <span className="type-label text-phosphor-text/80">TITLE</span>
              <input
                value={draft.title}
                maxLength={40}
                placeholder={projectName}
                onChange={(e) => update({ title: e.target.value })}
                className="retro-input px-3 py-2 font-mono text-base"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="type-label text-phosphor-text/80">TAGLINE</span>
              <input
                value={draft.subtitle}
                maxLength={60}
                placeholder="optional"
                onChange={(e) => update({ subtitle: e.target.value })}
                className="retro-input px-3 py-2 font-mono text-base"
              />
            </label>

            <div className="flex flex-col gap-2 sm:col-span-2">
              <span className="type-label text-phosphor-text/80">TITLE COLOR</span>
              <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="Title color">
                {Object.entries(catalog.colors).map(([name, hex]) => (
                  <button
                    key={name}
                    type="button"
                    role="radio"
                    aria-checked={draft.text_color === name}
                    aria-label={name}
                    title={name}
                    onClick={() => update({ text_color: name })}
                    className={clsx(
                      "h-11 w-11 border-2 transition-transform",
                      draft.text_color === name ? "scale-110 border-white" : "border-phosphor/20"
                    )}
                    style={{ backgroundColor: hex }}
                  />
                ))}
              </div>
            </div>

            <label className="flex flex-col gap-1">
              <span className="type-label text-phosphor-text/80">CALL WORD</span>
              <select
                value={draft.hit_text}
                onChange={(e) => update({ hit_text: e.target.value })}
                className="retro-input px-3 py-2 font-mono text-base"
              >
                <option value="">NONE (cut to the first video)</option>
                {catalog.words.map((word) => (
                  <option key={word} value={word}>{word}</option>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1">
              <span className="type-label text-phosphor-text/80">CUE</span>
              <select
                value={draft.sound}
                onChange={(e) => update({ sound: e.target.value })}
                disabled={!draft.hit_text}
                className="retro-input px-3 py-2 font-mono text-base disabled:opacity-50"
              >
                <option value="">NONE</option>
                {catalog.sounds.map((sound) => (
                  <option key={sound} value={sound}>{sound.toUpperCase()}</option>
                ))}
              </select>
            </label>

            <label className="flex flex-col gap-1 sm:col-span-2">
              <span className="type-label text-phosphor-text/80">
                LENGTH <span className="type-data">{draft.duration.toFixed(0)}s</span>
              </span>
              <input
                type="range"
                min={catalog.min_seconds}
                max={catalog.max_seconds}
                step={1}
                value={draft.duration}
                onChange={(e) => update({ duration: Number(e.target.value) })}
                className="w-full accent-current text-phosphor"
              />
              <span className="type-body">
                The title holds, then a corner 3·2·1 counts into the first video
                {draft.hit_text ? ", with the call word landing in the last 2.5 seconds" : ""}.
              </span>
            </label>

            <div className="sm:col-span-2">
              <button
                onClick={handleBuild}
                disabled={saving}
                className="crt-action retro-button-primary inline-flex items-center gap-2 px-4 py-2 font-retro text-lg tracking-[0.16em] disabled:cursor-not-allowed disabled:opacity-40"
              >
                {saving ? <Spinner className="h-3.5 w-3.5" /> : <Wand2 className="h-3.5 w-3.5" />}
                <span className="crt-action__label" data-text={intro ? "REBUILD INTRO" : "BUILD INTRO"}>
                  {intro ? "REBUILD INTRO" : "BUILD INTRO"}
                </span>
              </button>
            </div>
          </div>
        )}

        {error && <p className="mt-3 font-mono text-sm uppercase tracking-[0.14em] text-red-400">{error}</p>}
      </div>
    </div>
  );
}
