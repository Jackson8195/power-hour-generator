import { useEffect, useRef } from "react";
import { createPortal } from "react-dom";
import { X } from "lucide-react";
import type { TapePreview } from "../utils/types";

/** Shows a quick preview while it is being made, then plays it. */
export default function PreviewPlayer({ preview, onClose }: { preview: TapePreview; onClose: () => void }) {
  const close = useRef(onClose);
  close.current = onClose;
  const button = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    button.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") close.current();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const title = preview.kind === "join" ? "INTO THE NEXT CLIP" : "THE FIRST MINUTES";
  return createPortal(
    <div className="osd-backdrop !bg-black/90" onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className="relative w-full max-w-4xl border border-phosphor/15 bg-[#030608] p-4 sm:p-5"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between gap-4">
          <div>
            <p className="type-eyebrow">PREVIEW</p>
            <p className="type-display mt-1 text-3xl text-magenta-light">{title}</p>
          </div>
          <button
            ref={button}
            onClick={onClose}
            className="crt-action retro-button-secondary inline-flex shrink-0 items-center gap-2 px-3 py-2"
          >
            <X className="h-4 w-4" />
            <span className="crt-action__label type-label" data-text="CLOSE">
              CLOSE
            </span>
          </button>
        </div>
        {preview.status === "ready" ? (
          <video src={preview.url} controls autoPlay playsInline className="aspect-video w-full rounded-bezel bg-black" />
        ) : preview.status === "error" ? (
          <div className="osd-notice osd-notice--error" role="alert">
            <p className="osd-notice__title">NO PREVIEW</p>
            <p className="type-body mt-1 !text-inherit">{preview.error_message}</p>
          </div>
        ) : (
          <div className="flex aspect-video flex-col items-center justify-center bg-black px-8">
            <p className="type-display text-2xl text-phosphor-text">CUEING UP {Math.round(preview.progress)}%</p>
            <div className="retro-progress mt-4 h-2 w-full max-w-sm">
              <div className="retro-progress__bar h-full transition-all" style={{ width: `${preview.progress}%` }} />
            </div>
          </div>
        )}
        <p className="type-body mt-3">Low resolution on purpose. The timing, titles and sound are the real thing.</p>
      </div>
    </div>,
    document.body
  );
}
