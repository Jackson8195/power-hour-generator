import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { ChevronDown, Plus, SlidersHorizontal, X } from "lucide-react";
import clsx from "clsx";
import type { RenderOptions } from "../utils/types";
import { getRenderSettings, saveRenderSettings } from "../utils/api";
import SegmentedControl from "./SegmentedControl";

// Keep in sync with MAX_RULES / RULE_CHARS in backend/app/models/schemas.py.
const MAX_RULES = 10;
const RULE_CHARS = 60;
const RULE_IDEAS = ["Drink when someone sings along", "Left hand only", "No first names", "No pointing"];

type ToggleKey =
  | "include_counter"
  | "vcr_start"
  | "music_under"
  | "include_halfway"
  | "include_outro"
  | "include_countdown";
const TOGGLES: { key: ToggleKey; label: string; help: string }[] = [
  { key: "include_counter", label: "Counter", help: "12 / 60 in the top-right corner" },
  { key: "vcr_start", label: "VCR start", help: "Static and PLAY on the first video" },
  { key: "music_under", label: "Music under transitions", help: "The music plays on quietly under the drink countdown" },
  { key: "include_halfway", label: "Halfway card", help: "One card at the midpoint" },
  { key: "include_outro", label: "Ending card", help: "STOP and THE END instead of a hard stop" },
  { key: "include_countdown", label: "5-4-3-2-1 on clips", help: "Only where no transition follows" },
];

/** How the finished tape looks and sounds. Saved with the project as you change it. */
export default function RenderSettingsPanel({ projectId, onSaved }: { projectId: number; onSaved: () => void }) {
  const [options, setOptions] = useState<RenderOptions | null>(null);
  const [open, setOpen] = useState(false);
  const [rule, setRule] = useState("");
  const [error, setError] = useState("");
  const saves = useRef(0);

  useEffect(() => {
    getRenderSettings(projectId)
      .then(setOptions)
      .catch((err) => setError(err instanceof Error ? err.message : "Could not load the render settings."));
  }, [projectId]);

  async function change(patch: Partial<RenderOptions>) {
    if (!options) return;
    const next = { ...options, ...patch };
    setOptions(next);
    setError("");
    const save = ++saves.current;
    try {
      const saved = await saveRenderSettings(projectId, next);
      if (save === saves.current) setOptions(saved); // otherwise a newer change is already on its way
      onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save the render settings.");
    }
  }

  function addRule(text: string) {
    const clean = text.trim();
    if (!options || !clean || options.rules.length >= MAX_RULES) return;
    void change({ rules: [...options.rules, clean] });
    setRule("");
  }

  const titles = { start: "titles on", reveal: "guess it", off: "no titles" };
  const summary = options
    ? [
        options.resolution === "1920x1080" ? "1080p" : "720p",
        titles[options.now_playing],
        options.rules.length ? `${options.rules.length} house rule${options.rules.length === 1 ? "" : "s"}` : "",
      ]
        .filter(Boolean)
        .join(" · ")
    : "Loading…";

  return (
    <div className="retro-panel retro-panel--labeled mb-6 p-5 pt-6">
      <span className="retro-panel__label">RENDER SETTINGS</span>
      <div className="relative z-10">
        <button
          type="button"
          onClick={() => setOpen((current) => !current)}
          aria-expanded={open}
          className="flex min-h-[2.75rem] w-full items-center gap-3 text-left"
        >
          <SlidersHorizontal className="h-4 w-4 text-magenta-soft" />
          <span className="type-label flex-1 text-phosphor-text">{summary}</span>
          <ChevronDown className={clsx("h-5 w-5 text-phosphor-text/70 transition-transform", open && "rotate-180")} />
        </button>

        {open && options ? (
          <div className="mt-4 grid grid-cols-[minmax(0,1fr)] gap-6 lg:grid-cols-2">
            <div className="space-y-5">
              <Choice label="Quality">
                <SegmentedControl
                  label="Quality"
                  value={options.resolution}
                  onChange={(resolution) => void change({ resolution })}
                  options={[
                    { value: "1920x1080", label: "1080p" },
                    { value: "1280x720", label: "720p" },
                  ]}
                />
              </Choice>
              <Choice
                label="Title and artist"
                help={options.now_playing === "reveal" ? "Songs show \"Guess the Song\" and a countdown to the answer. Other videos show their title as usual." : ""}
              >
                <SegmentedControl
                  label="Title and artist"
                  value={options.now_playing}
                  onChange={(now_playing) => void change({ now_playing })}
                  options={[
                    { value: "start", label: "AT START" },
                    { value: "reveal", label: "GUESS IT", pink: true },
                    { value: "off", label: "OFF" },
                  ]}
                />
              </Choice>
              <Choice
                label="Picture"
                help={
                  options.framing === "smart"
                    ? "Removes baked-in black bars and fills the sides with a soft blur."
                    : "Leaves every video as it was uploaded, black bars and all."
                }
              >
                <SegmentedControl
                  label="Picture"
                  value={options.framing}
                  onChange={(framing) => void change({ framing })}
                  options={[
                    { value: "smart", label: "FILL SCREEN" },
                    { value: "original", label: "ORIGINAL" },
                  ]}
                />
              </Choice>
            </div>

            <div className="space-y-2">
              {TOGGLES.map((toggle) => (
                <label key={toggle.key} className="flex min-h-[2.75rem] cursor-pointer items-start gap-3">
                  <input
                    type="checkbox"
                    checked={options[toggle.key]}
                    onChange={(event) => void change({ [toggle.key]: event.target.checked })}
                    className="mt-1 h-5 w-5 shrink-0 accent-[#1affe4]"
                  />
                  <span>
                    <span className="type-label block text-phosphor-text">{toggle.label}</span>
                    <span className="type-body">{toggle.help}</span>
                  </span>
                </label>
              ))}
            </div>

            <div className="lg:col-span-2">
              <p className="type-label text-phosphor-text">House rules</p>
              <p className="type-body">Each one gets its own card, spread through the hour.</p>
              {options.rules.length ? (
                <ol className="mt-3 space-y-2">
                  {options.rules.map((text, index) => (
                    <li key={`${index}-${text}`} className="flex items-center gap-3 border border-phosphor/12 px-3 py-1">
                      <span className="type-body min-w-0 flex-1 break-words !text-magenta-text">{text}</span>
                      <button
                        type="button"
                        onClick={() => void change({ rules: options.rules.filter((_, i) => i !== index) })}
                        className="icon-button shrink-0"
                        aria-label={`Remove rule: ${text}`}
                      >
                        <X className="h-4 w-4" />
                      </button>
                    </li>
                  ))}
                </ol>
              ) : null}
              {options.rules.length < MAX_RULES ? (
                <>
                  <form
                    className="mt-3 flex gap-2"
                    onSubmit={(event) => {
                      event.preventDefault();
                      addRule(rule);
                    }}
                  >
                    <input
                      value={rule}
                      maxLength={RULE_CHARS}
                      onChange={(event) => setRule(event.target.value)}
                      placeholder="Drink when they say..."
                      aria-label="New house rule"
                      className="retro-input min-w-0 flex-1 px-3 py-2 font-mono text-sm"
                    />
                    <button
                      type="submit"
                      disabled={!rule.trim()}
                      className="crt-action retro-button-secondary inline-flex items-center gap-2 px-3 py-2 disabled:opacity-40"
                    >
                      <Plus className="h-4 w-4" />
                      <span className="crt-action__label type-label" data-text="ADD">
                        ADD
                      </span>
                    </button>
                  </form>
                  <div className="mt-2 flex flex-wrap gap-2">
                    {RULE_IDEAS.filter((idea) => !options.rules.includes(idea)).map((idea) => (
                      <button
                        key={idea}
                        type="button"
                        onClick={() => addRule(idea)}
                        className="retro-chip retro-chip--dim hover:text-phosphor"
                      >
                        + {idea}
                      </button>
                    ))}
                  </div>
                </>
              ) : null}
            </div>
          </div>
        ) : null}
        {error ? (
          <p className="type-body mt-3 !text-status-error" role="alert">
            {error}
          </p>
        ) : null}
      </div>
    </div>
  );
}

function Choice({ label, help, children }: { label: string; help?: string; children: ReactNode }) {
  return (
    <div>
      <p className="type-label mb-1 text-phosphor-text">{label}</p>
      {children}
      {help ? <p className="type-body mt-1">{help}</p> : null}
    </div>
  );
}
