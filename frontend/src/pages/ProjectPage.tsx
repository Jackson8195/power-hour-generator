import { useEffect, useState, useCallback, useRef } from "react";
import {
  DndContext,
  closestCenter,
  PointerSensor,
  KeyboardSensor,
  useSensor,
  useSensors,
  type DragEndEvent,
} from "@dnd-kit/core";
import {
  SortableContext,
  sortableKeyboardCoordinates,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import { Link, useParams } from "react-router-dom";
import {
  Search,
  Download,
  Trash2,
  Play,
  Replace,
  X,
} from "lucide-react";
import Spinner from "../components/Spinner";
import type {
  Clip,
  ClipAnalysis,
  ProjectDetail,
  RenderProgress,
  SearchResult,
  TapePreview,
} from "../utils/types";
import {
  ApiError,
  addClip,
  cancelRender,
  commitClipSelection,
  connectRenderWs,
  deleteClip,
  getActiveRender,
  getAiTransitions,
  getClipAnalysis,
  getRecommendedTracks,
  getPreview,
  getProject,
  getTapeTimeline,
  reorderClips,
  replaceClipSource,
  searchYouTube,
  startDownload,
  startPreview,
  startRender,
  stopPreview,
  updateClip,
} from "../utils/api";
import clsx from "clsx";
import CrtStaticText from "../components/CrtStaticText";
import ChangeoverBuilder from "../components/ChangeoverBuilder";
import IntroBuilder from "../components/IntroBuilder";
import AiTransitionReview from "../components/AiTransitionReview";
import ClipReviewCard, { isTrimmed, type SaveState } from "../components/ClipReviewCard";
import PreviewPlayer from "../components/PreviewPlayer";
import RenderSettingsPanel from "../components/RenderSettingsPanel";
import TapeOverview from "../components/TapeOverview";
import type { DraftRange } from "../components/WaveformRangeEditor";
import { formatTime } from "../utils/time";
import StudioPage from "../components/StudioPage";
import SegmentedControl from "../components/SegmentedControl";
import { usePageCrumb } from "../components/StudioNav";
import { useConfirm } from "../components/ConfirmDialog";

const AUTOSAVE_MS = 600;
const PREVIEW_POLL_MS = 700;
const CHECKED_KEY = "power-hour-checked-clips-";

function messageOf(err: unknown, fallback: string) {
  return err instanceof Error && err.message ? err.message : fallback;
}

/** Why a render would skip this clip. */
function leftOutReason(clip: Clip) {
  if (clip.status === "error") return "download failed";
  if (clip.status !== "ready") return "still downloading";
  return "no range picked yet";
}

function loadChecked(projectId: number): number[] {
  try {
    const stored = JSON.parse(window.localStorage.getItem(CHECKED_KEY + projectId) ?? "[]");
    return Array.isArray(stored) ? stored : [];
  } catch {
    return [];
  }
}

function formatSearchSourceLabel(source: string): string {
  if (source === "youtube_api") return "YOUTUBE API";
  if (source === "yt_dlp") return "YT-DLP";
  return source ? source.replace(/_/g, " ").toUpperCase() : "";
}

export default function ProjectPage() {
  const { id } = useParams<{ id: string }>();
  const projectId = Number(id);

  const [project, setProject] = useState<ProjectDetail | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [musicOnly, setMusicOnly] = useState(true);
  const [searchResults, setSearchResults] = useState<SearchResult[]>([]);
  const [recommendedResults, setRecommendedResults] = useState<SearchResult[]>([]);
  const [searching, setSearching] = useState(false);
  const [loadingRecommendations, setLoadingRecommendations] = useState(false);
  const [renderProgress, setRenderProgress] = useState<RenderProgress | null>(null);
  const [renderError, setRenderError] = useState<string | null>(null);
  const [renderNotice, setRenderNotice] = useState<string | null>(null);
  const [activeRenderId, setActiveRenderId] = useState<number | null>(null);
  const renderWsRef = useRef<WebSocket | null>(null);
  const [activeTab, setActiveTab] = useState<"search" | "timeline">("search");
  const dndSensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 8 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates })
  );
  const [expandedClipId, setExpandedClipId] = useState<number | null>(null);
  // Kept with the media it describes: a trim or a swapped video makes it stale.
  const [analysisByClip, setAnalysisByClip] = useState<Record<number, { media: string; analysis: ClipAnalysis }>>({});
  const [loadingAnalysis, setLoadingAnalysis] = useState<Record<number, boolean>>({});
  const [draftRanges, setDraftRanges] = useState<Record<number, DraftRange>>({});
  const [saveStates, setSaveStates] = useState<Record<number, SaveState>>({});
  const [committingClipIds, setCommittingClipIds] = useState<Record<number, boolean>>({});
  // A save or trim the server refused or that failed, shown on that clip until the next attempt.
  const [clipNotices, setClipNotices] = useState<Record<number, string>>({});
  // Anything else that went wrong, shown until dismissed.
  const [problem, setProblem] = useState("");
  const [searchedFor, setSearchedFor] = useState("");
  const [addingIds, setAddingIds] = useState<string[]>([]);
  // The clip whose video is being swapped: search results then replace it instead of adding.
  const [replacing, setReplacing] = useState<Clip | null>(null);
  const [checkedIds, setCheckedIds] = useState<number[]>(() => loadChecked(projectId));
  const [undoOrder, setUndoOrder] = useState<number[] | null>(null);
  const [preview, setPreview] = useState<TapePreview | null>(null);
  const [tapeSeconds, setTapeSeconds] = useState(0);
  const [settingsSaves, setSettingsSaves] = useState(0);
  const confirm = useConfirm();
  usePageCrumb(project?.name);
  // AI transitions made by the AI build: reviewable here too (trim, text) until the render.
  const [hasAiTransitions, setHasAiTransitions] = useState(false);
  // The AI build wrote the intro title and nobody has edited it yet.
  const [aiIntro, setAiIntro] = useState(false);
  const [transitionPrompt, setTransitionPrompt] = useState("");
  const [drinkText, setDrinkText] = useState("DRINK!");

  useEffect(() => {
    getAiTransitions(projectId)
      .then((review) => setHasAiTransitions(review.transitions.length > 0))
      .catch(() => setHasAiTransitions(false));
  }, [projectId]);

  // The range (and media) each clip had on the server at the last load. A draft that still
  // matches it has not been touched here, so it follows the server (e.g. a range saved on the
  // phone); a draft that differs is an unsaved edit on this device and is kept.
  const serverRanges = useRef<Record<number, DraftRange & { media: string }>>({});
  const dragging = useRef(false);
  // Counts local changes, so a poll that was already on its way can't undo one.
  const localChanges = useRef(0);

  const loadProject = useCallback(async () => {
    const changesBefore = localChanges.current;
    try {
      const data = await getProject(projectId);
      // Don't reshuffle the list under a finger mid-drag, or show what an edit just replaced.
      if (dragging.current || changesBefore !== localChanges.current) return;
      setProject(data);
      // Captured outside the updater: React may run updaters twice (StrictMode), so they
      // must not read a ref they also change.
      const baseline = serverRanges.current;
      serverRanges.current = Object.fromEntries(
        data.clips.map((clip) => [clip.id, { start: clip.start_time, end: clip.end_time, media: clip.preview_url }])
      );
      setDraftRanges((prev) => {
        const next: Record<number, DraftRange> = {};
        for (const clip of data.clips) {
          const server = { start: clip.start_time, end: clip.end_time };
          const before = baseline[clip.id];
          const local = prev[clip.id];
          const untouched = !local || !before || (local.start === before.start && local.end === before.end);
          // Times picked on other media (it was trimmed or swapped since) mean nothing now.
          next[clip.id] = untouched || before.media !== clip.preview_url ? server : local;
        }
        return next;
      });
    } catch (err) {
      console.error("Failed to load project:", err);
    }
  }, [projectId]);

  // ─── Autosave: edits wait here for a moment, then go out one at a time. ───
  const pendingRanges = useRef<Record<number, DraftRange & { media: string }>>({});
  const saveTimer = useRef(0);
  const saveChain = useRef<Promise<boolean>>(Promise.resolve(true));

  /** Save every waiting range now. False when one could not be saved. */
  const flushDrafts = useCallback((): Promise<boolean> => {
    window.clearTimeout(saveTimer.current);
    async function saveAll() {
      let ok = true;
      for (const id of Object.keys(pendingRanges.current).map(Number)) {
        const sent = pendingRanges.current[id];
        delete pendingRanges.current[id];
        setSaveStates((prev) => ({ ...prev, [id]: "saving" }));
        try {
          const saved = await updateClip(id, {
            start_time: sent.start,
            end_time: sent.end,
            expected_media: sent.media,
          });
          localChanges.current += 1;
          const server = { start: saved.start_time, end: saved.end_time };
          serverRanges.current = { ...serverRanges.current, [id]: { ...server, media: saved.preview_url } };
          setProject((prev) => prev && { ...prev, clips: prev.clips.map((c) => (c.id === id ? saved : c)) });
          // Still what was sent (no newer drag): show what the server made of it.
          setDraftRanges((prev) => {
            const local = prev[id];
            return local && local.start === sent.start && local.end === sent.end ? { ...prev, [id]: server } : prev;
          });
          setSaveStates((prev) => ({ ...prev, [id]: "saved" }));
          setClipNotices((prev) => ({ ...prev, [id]: "" }));
        } catch (err) {
          ok = false;
          const gone = err instanceof ApiError && (err.status === 409 || err.status === 404);
          if (gone) {
            // Changed or deleted on another device: drop this edit and show the current version.
            const server = serverRanges.current[id];
            if (server) setDraftRanges((prev) => ({ ...prev, [id]: { start: server.start, end: server.end } }));
          } else if (!pendingRanges.current[id]) {
            pendingRanges.current[id] = sent; // goes out again with the next save
          }
          setSaveStates((prev) => ({ ...prev, [id]: "error" }));
          setClipNotices((prev) => ({ ...prev, [id]: messageOf(err, "This range could not be saved.") }));
          if (gone) void loadProject();
        }
      }
      return ok;
    }
    saveChain.current = saveChain.current.then(saveAll);
    return saveChain.current;
  }, [loadProject]);

  function queueDraft(clip: Clip, range: DraftRange) {
    if (range.end <= range.start) return;
    localChanges.current += 1;
    pendingRanges.current[clip.id] = { ...range, media: clip.preview_url };
  }

  function changeDraft(clip: Clip, range: DraftRange) {
    setDraftRanges((prev) => ({ ...prev, [clip.id]: range }));
    queueDraft(clip, range);
    window.clearTimeout(saveTimer.current);
    saveTimer.current = window.setTimeout(() => void flushDrafts(), AUTOSAVE_MS);
  }

  // Leaving the page or switching apps never loses the last drag.
  useEffect(() => {
    const save = () => {
      if (document.hidden) void flushDrafts();
    };
    document.addEventListener("visibilitychange", save);
    window.addEventListener("pagehide", flushDrafts);
    return () => {
      document.removeEventListener("visibilitychange", save);
      window.removeEventListener("pagehide", flushDrafts);
      void flushDrafts();
    };
  }, [flushDrafts]);

  useEffect(() => {
    window.localStorage.setItem(CHECKED_KEY + projectId, JSON.stringify(checkedIds));
  }, [checkedIds, projectId]);

  // Running time of a render right now. Follows every reload, so transitions count too.
  useEffect(() => {
    let current = true;
    getTapeTimeline(projectId)
      .then((tape) => current && setTapeSeconds(tape.seconds))
      .catch(() => {});
    return () => {
      current = false;
    };
  }, [projectId, project, settingsSaves]);

  useEffect(() => {
    loadProject();
  }, [loadProject]);

  const loadRecommendations = useCallback(async () => {
    setLoadingRecommendations(true);
    try {
      const results = await getRecommendedTracks(projectId);
      setRecommendedResults(results);
    } catch (err) {
      console.error("Failed to load recommendations:", err);
    } finally {
      setLoadingRecommendations(false);
    }
  }, [projectId]);

  useEffect(() => {
    loadRecommendations();
  }, [loadRecommendations]);

  // Keep in step with the other device (desktop <-> phone): poll while visible, faster while
  // clips are downloading, and catch up as soon as the tab or app comes back to the front.
  const cleanup = project?.cleanup ?? null;
  const busyClips = Boolean(
    cleanup || project?.clips.some((c) => c.status === "pending" || c.status === "downloading" || c.status === "analyzing")
  );
  useEffect(() => {
    const sync = () => {
      if (document.hidden) return;
      void loadProject();
      if (!renderWsRef.current) {
        getActiveRender(projectId)
          .then((active) => {
            if (active && !renderWsRef.current) connectToRender(active.render_id);
          })
          .catch(() => {});
      }
    };
    const interval = window.setInterval(sync, busyClips ? 3000 : 5000);
    document.addEventListener("visibilitychange", sync);
    window.addEventListener("focus", sync);
    return () => {
      window.clearInterval(interval);
      document.removeEventListener("visibilitychange", sync);
      window.removeEventListener("focus", sync);
    };
    // connectToRender only touches refs and setters
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [busyClips, loadProject, projectId]);

  function connectToRender(renderId: number) {
    renderWsRef.current?.close();
    setActiveRenderId(renderId);
    const ws = connectRenderWs(renderId, (data) => {
      setRenderProgress(data);
      if (data.status === "complete" || data.status === "error") {
        ws.close();
        renderWsRef.current = null;
        setActiveRenderId(null);
        void loadProject(); // it may be trimming its clips now
      }
    });
    renderWsRef.current = ws;
  }

  useEffect(() => {
    getActiveRender(projectId).then((active) => {
      if (active) connectToRender(active.render_id);
    }).catch(() => {});
    return () => renderWsRef.current?.close();
  }, [projectId]);

  async function ensureAnalysis(clip: Clip) {
    const { id: clipId, preview_url: media } = clip;
    if (analysisByClip[clipId]?.media === media) return;
    setLoadingAnalysis((prev) => ({ ...prev, [clipId]: true }));
    try {
      const analysis = await getClipAnalysis(clipId);
      setAnalysisByClip((prev) => ({ ...prev, [clipId]: { media, analysis } }));
      // Nothing chosen yet: start from the suggestion, unsaved until the user takes it.
      setDraftRanges((prev) => {
        const current = prev[clipId];
        if (current && current.end > current.start) return prev;
        return { ...prev, [clipId]: { start: analysis.suggested_start, end: analysis.suggested_end } };
      });
    } catch (err) {
      setClipNotices((prev) => ({ ...prev, [clipId]: messageOf(err, "The waveform could not be loaded.") }));
    } finally {
      setLoadingAnalysis((prev) => ({ ...prev, [clipId]: false }));
    }
  }

  // Load the open clip's waveform, and again when its media changes under it.
  const openClip = project?.clips.find((clip) => clip.id === expandedClipId);
  const openMedia = openClip?.status === "ready" ? openClip.preview_url : "";
  useEffect(() => {
    if (openClip && openMedia) void ensureAnalysis(openClip);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [expandedClipId, openMedia]);

  async function runSearch(query: string) {
    if (!query.trim()) return;
    setSearching(true);
    setProblem("");
    try {
      setSearchResults(await searchYouTube(query, 10, projectId, musicOnly));
      setSearchedFor(query);
    } catch (err) {
      setProblem(`Search failed: ${messageOf(err, "try again in a moment.")}`);
    } finally {
      setSearching(false);
    }
  }

  async function handleAddClip(result: SearchResult, isSong: boolean) {
    if (!project) return;
    setAddingIds((prev) => [...prev, result.youtube_id]);
    setProblem("");
    try {
      const clip = await addClip(projectId, {
        source_url: `https://www.youtube.com/watch?v=${result.youtube_id}`,
        source_title: result.title,
        source_artist: result.artist,
        source_thumbnail: result.thumbnail,
        youtube_id: result.youtube_id,
        position: project.clips.length,
        kind: isSong ? "song" : "", // otherwise the server listens to it
      });
      try {
        await startDownload(clip.id);
      } catch (err) {
        await deleteClip(clip.id).catch(() => {}); // or it would wait forever
        throw err;
      }
      await loadProject();
      setSearchResults((prev) => prev.filter((r) => r.youtube_id !== result.youtube_id));
      setRecommendedResults((prev) => prev.filter((r) => r.youtube_id !== result.youtube_id));
      void loadRecommendations();
    } catch (err) {
      setProblem(`"${result.title}" was not added: ${messageOf(err, "try again in a moment.")}`);
    } finally {
      setAddingIds((prev) => prev.filter((id) => id !== result.youtube_id));
    }
  }

  async function handleRetry(clip: Clip) {
    setProblem("");
    try {
      await startDownload(clip.id);
      await loadProject();
    } catch (err) {
      setProblem(`Could not retry "${clip.source_title}": ${messageOf(err, "try again in a moment.")}`);
    }
  }

  function handleFindReplacement(clip: Clip) {
    const query = `${clip.screen_artist} ${clip.screen_title}`.trim();
    setReplacing(clip);
    setSearchQuery(query);
    setSearchResults([]);
    setActiveTab("search");
    void runSearch(query);
  }

  async function handleReplace(result: SearchResult) {
    const clip = replacing;
    if (!clip) return;
    if (clip.has_selection) {
      const ok = await confirm({
        title: "SWAP THE VIDEO?",
        body: (
          <>
            <span className="text-magenta-text">{result.title}</span> takes this clip&apos;s place in the order. The old
            video and its range are deleted, so you pick a new range once it has downloaded.
          </>
        ),
        confirmLabel: "SWAP IT",
      });
      if (!ok) return;
    }
    setProblem("");
    try {
      delete pendingRanges.current[clip.id];
      await saveChain.current;
      await replaceClipSource(clip.id, {
        youtube_id: result.youtube_id,
        source_title: result.title,
        source_artist: result.artist,
        source_thumbnail: result.thumbnail,
        kind: clip.kind,
      });
      setReplacing(null);
      setSearchResults([]);
      setSearchedFor("");
      setSearchQuery("");
      setCheckedIds((prev) => prev.filter((id) => id !== clip.id));
      setClipNotices((prev) => ({ ...prev, [clip.id]: "" }));
      setActiveTab("timeline");
      localChanges.current += 1;
    } catch (err) {
      setProblem(`The video was not swapped: ${messageOf(err, "try again in a moment.")}`);
      return;
    }
    await handleRetry(clip); // starts its download
  }

  async function handleTextChange(
    clip: Clip,
    change: { display_title?: string; display_artist?: string; kind?: Clip["kind"] }
  ) {
    try {
      const saved = await updateClip(clip.id, change);
      localChanges.current += 1;
      setProject((prev) => prev && { ...prev, clips: prev.clips.map((c) => (c.id === clip.id ? saved : c)) });
    } catch (err) {
      setClipNotices((prev) => ({ ...prev, [clip.id]: messageOf(err, "That could not be saved.") }));
    }
  }

  /** OK, NEXT: keep this range and open the next clip that has not been checked. */
  async function handleApprove(clip: Clip) {
    const draft = draftRanges[clip.id];
    if (!project || !draft || draft.end <= draft.start) return;
    if (draft.start !== clip.start_time || draft.end !== clip.end_time) queueDraft(clip, draft);
    if (!(await flushDrafts())) return; // the clip says why
    const checked = new Set([...checkedIds, clip.id]);
    setCheckedIds([...checked]);
    const at = project.clips.findIndex((c) => c.id === clip.id);
    const rest = [...project.clips.slice(at + 1), ...project.clips.slice(0, at)];
    setExpandedClipId(rest.find((c) => c.status === "ready" && !c.file_missing && !checked.has(c.id))?.id ?? null);
  }

  async function handlePreview(kind: TapePreview["kind"], clipId?: number) {
    if (!(await flushDrafts())) {
      setProblem("One of your ranges could not be saved. Check the clip marked Not saved.");
      return;
    }
    try {
      setPreview(await startPreview(projectId, { kind, clip_id: clipId }));
    } catch (err) {
      setProblem(`No preview: ${messageOf(err, "try again in a moment.")}`);
    }
  }

  const buildingPreview = preview?.status === "building" ? preview.preview_id : "";
  useEffect(() => {
    if (!buildingPreview) return;
    const timer = window.setInterval(() => {
      getPreview(projectId)
        .then((next) => setPreview((prev) => (prev && next.preview_id === prev.preview_id ? next : prev)))
        .catch((err) => {
          // Gone: another device asked for a different preview, or the server restarted.
          if (!(err instanceof ApiError)) return;
          setPreview((prev) => prev && { ...prev, status: "error", error_message: "The preview was stopped." });
        });
    }, PREVIEW_POLL_MS);
    return () => window.clearInterval(timer);
  }, [buildingPreview, projectId]);

  function closePreview() {
    if (preview?.status === "building") void stopPreview(projectId).catch(() => {});
    setPreview(null);
  }

  function handleDragEnd(event: DragEndEvent) {
    dragging.current = false;
    if (!project) return;
    const { active, over } = event;
    if (!over || active.id === over.id) return;
    const oldIndex = project.clips.findIndex((c) => c.id === active.id);
    const newIndex = project.clips.findIndex((c) => c.id === over.id);
    const reordered = [...project.clips];
    const [moved] = reordered.splice(oldIndex, 1);
    reordered.splice(newIndex, 0, moved);
    setUndoOrder(null);
    void handleReorder(reordered.map((c) => c.id));
  }

  async function handleReorder(clipIds: number[]) {
    if (!project) return;
    // Optimistically reorder in UI
    const reordered = clipIds.map((id) => project.clips.find((c) => c.id === id)!);
    localChanges.current += 1;
    setProject({ ...project, clips: reordered });
    try {
      await reorderClips(project.id, clipIds);
      localChanges.current += 1;
    } catch (err) {
      setProblem(`The new order was not saved: ${messageOf(err, "try again in a moment.")}`);
      await loadProject();
    }
  }

  /** Shuffle and build up: one tap changes the whole order, so it can be undone. */
  function handleArrange(clips: Clip[]) {
    if (!project) return;
    setUndoOrder((current) => current ?? project.clips.map((c) => c.id));
    void handleReorder(clips.map((c) => c.id));
  }

  function handleUndoOrder() {
    if (!project || !undoOrder) return;
    const ids = project.clips.map((c) => c.id);
    // Clips may have been added or removed since.
    const order = [...undoOrder.filter((id) => ids.includes(id)), ...ids.filter((id) => !undoOrder.includes(id))];
    setUndoOrder(null);
    void handleReorder(order);
  }

  async function handleDeleteClip(clip: Clip) {
    const clipId = clip.id;
    const ok = await confirm({
      title: "REMOVE CLIP?",
      body: (
        <>
          <span className="text-magenta-text">{clip.source_title || "This clip"}</span> and its downloaded media
          and analysis will be deleted. You can search for it and add it again later.
        </>
      ),
      confirmLabel: "REMOVE",
      tone: "danger",
    });
    if (!ok) return;
    try {
      await deleteClip(clipId);
      setExpandedClipId((current) => (current === clipId ? null : current));
      await loadProject();
      await loadRecommendations();
    } catch (err) {
      setProblem(`The clip was not removed: ${messageOf(err, "try again in a moment.")}`);
    }
  }

  function handleExpandClip(clip: Clip) {
    void flushDrafts();
    setExpandedClipId((current) => (current === clip.id ? null : clip.id));
  }

  async function handleCommitSelection(clip: Clip) {
    const draft = draftRanges[clip.id];
    if (!draft || draft.end <= draft.start) return;
    const ok = await confirm({
      title: "TRIM AND DISCARD?",
      body: (
        <>
          This cuts the final clip ({formatTime(draft.start)} to {formatTime(draft.end)}) and deletes the full source
          download. A little footage either side is kept, so you can still nudge the edges. For a different part of the
          video you would have to download it again.
        </>
      ),
      confirmLabel: "TRIM IT",
    });
    if (!ok) return;

    setCommittingClipIds((prev) => ({ ...prev, [clip.id]: true }));
    setClipNotices((prev) => ({ ...prev, [clip.id]: "" }));
    try {
      // Saved first, so nothing picked on the full video is still waiting once it is gone.
      queueDraft(clip, draft);
      if (!(await flushDrafts())) return;
      await commitClipSelection(clip.id, { start_time: draft.start, end_time: draft.end });
      localChanges.current += 1;
      setSaveStates((prev) => {
        const next = { ...prev };
        delete next[clip.id];
        return next;
      });
      await loadProject();
    } catch (err) {
      setClipNotices((prev) => ({ ...prev, [clip.id]: messageOf(err, "Trim failed") }));
      // 409: another device already trimmed it. Pull the current state so this one shows it too.
      if (err instanceof ApiError && err.status === 409) await loadProject();
    } finally {
      setCommittingClipIds((prev) => ({ ...prev, [clip.id]: false }));
    }
  }

  // Clips with a saved range that still point at their full download (AI review flow, or a
  // manual clip saved but not trimmed): rendering trims them afterwards.
  const sourceClips = (project?.clips ?? []).filter(
    (c) => c.status === "ready" && c.has_selection && !isTrimmed(c)
  );

  async function handleStartRender() {
    // The render uses what the server has: get the last drag there first.
    if (!(await flushDrafts())) {
      setRenderError("One of your ranges could not be saved. Check the clip marked Not saved, then render again.");
      return;
    }
    // Asked fresh: another device, or a save just now, may have changed what goes in.
    let current: ProjectDetail;
    try {
      current = await getProject(projectId);
    } catch (err) {
      setRenderError(messageOf(err, "The project could not be loaded. Try again in a moment."));
      return;
    }
    const leftOut = current.clips.filter((c) => c.status !== "ready" || !c.has_selection);
    if (leftOut.length > 0 && leftOut.length < current.clips.length) {
      const ok = await confirm({
        title: `${leftOut.length} CLIP${leftOut.length === 1 ? "" : "S"} WILL BE LEFT OUT`,
        body: (
          <>
            {leftOut.length === 1 ? "This one is" : "These are"} not ready to render:
            <ul className="mt-3 max-h-56 space-y-1 overflow-y-auto">
              {leftOut.map((c) => (
                <li key={c.id}>
                  <span className="text-magenta-text">
                    #{current.clips.indexOf(c) + 1} {c.screen_title || c.source_title || "Untitled"}
                  </span>{" "}
                  · {leftOutReason(c)}
                </li>
              ))}
            </ul>
          </>
        ),
        confirmLabel: "RENDER WITHOUT",
        cancelLabel: "FIX FIRST",
      });
      if (!ok) {
        setActiveTab("timeline");
        setExpandedClipId(leftOut.find((c) => c.status === "ready")?.id ?? null);
        return;
      }
    }
    const onSource = current.clips.filter((c) => c.status === "ready" && c.has_selection && !isTrimmed(c)).length;
    if (onSource > 0) {
      const ok = await confirm({
        title: "RENDER IT?",
        body: (
          <>
            {onSource} clip{onSource === 1 ? " is" : "s are"} still on {onSource === 1 ? "its" : "their"} full source
            video. The render uses your ranges as they are now. When it finishes,{" "}
            {onSource === 1 ? "it's trimmed to its range and the full video is" : "they're trimmed to their ranges and the full videos are"}{" "}
            deleted to free up space, which can take a few minutes. A little footage either side is kept, so you can still nudge the edges.
          </>
        ),
        confirmLabel: "RENDER",
      });
      if (!ok) return;
    }
    setRenderError(null);
    setRenderNotice(null);
    setRenderProgress(null);
    try {
      const { render_id, clips_included, clips_skipped } = await startRender(projectId, {
        finalize_sources: onSource > 0,
      });
      if (clips_skipped.length > 0) {
        setRenderNotice(
          `Rendering ${clips_included} clip${clips_included === 1 ? "" : "s"}. Skipped ${clips_skipped.length} not ready or without a saved range: ${clips_skipped.join(", ")}`
        );
      }
      connectToRender(render_id);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Render failed";
      setRenderError(msg);
    }
  }

  async function handleCancelRender() {
    if (!activeRenderId) return;
    try {
      await cancelRender(activeRenderId);
      renderWsRef.current?.close();
      renderWsRef.current = null;
      setActiveRenderId(null);
      setRenderProgress(null);
    } catch (err) {
      setRenderError(`The render was not cancelled: ${messageOf(err, "try again in a moment.")}`);
    }
  }

  if (!project) {
    return (
      <StudioPage eyebrow="EDIT MIXTAPE" title="LOADING PROJECT...">
        <div className="retro-panel px-6 py-16 text-center">
          <div className="tracking-loader mx-auto max-w-xs" />
        </div>
      </StudioPage>
    );
  }

  const reviewedClips = project.clips.filter((c) => c.has_selection);
  const rendering = renderProgress?.status === "rendering";
  const renderLabel = rendering ? "RENDERING" : cleanup ? "TRIMMING CLIPS" : "RENDER VIDEO";

  return (
    <StudioPage
      eyebrow="EDIT MIXTAPE"
      title={project.name.toUpperCase()}
      stickyHeader
      subtitle={
        <span>
          <span className="text-magenta-text">{reviewedClips.length}</span> of {project.clips.length} clips have a
          locked-in range.
        </span>
      }
      actions={
        <>
          {rendering ? (
            <div className="flex min-w-[10rem] flex-col gap-1">
              <span className="type-label flex justify-between text-phosphor-text">
                <span className="rec-light !text-lg">REC</span>
                <span>{Math.round(renderProgress?.progress ?? 0)}%</span>
              </span>
              <div className="retro-progress h-2">
                <div className="retro-progress__bar h-full transition-all" style={{ width: `${renderProgress?.progress ?? 0}%` }} />
              </div>
            </div>
          ) : null}
          <button
            onClick={handleStartRender}
            disabled={reviewedClips.length === 0 || rendering || Boolean(cleanup)}
            title={
              cleanup
                ? "The last render is still trimming its clips"
                : reviewedClips.length === 0
                  ? "Save a range on at least one clip first"
                  : undefined
            }
            className="crt-action retro-button-primary inline-flex items-center justify-center gap-3 px-5 py-3 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {rendering || cleanup ? <Spinner className="h-4 w-4" /> : <Play className="h-4 w-4" />}
            <span className="crt-action__label type-label" data-text={renderLabel}>
              {renderLabel}
            </span>
          </button>
        </>
      }
    >
      <div>
          {renderError && (
            <div className="osd-notice osd-notice--error mb-6">
              <p className="osd-notice__title">RENDER FAILED</p>
              <p className="type-body mt-1 !text-inherit">{renderError}</p>
            </div>
          )}

          {renderNotice && (
            <div className="osd-notice osd-notice--warn mb-6">
              <p className="osd-notice__title">HEADS UP</p>
              <p className="type-body mt-1 !text-inherit">{renderNotice}</p>
            </div>
          )}

          {renderProgress && (
            <div className="retro-panel retro-panel--labeled mb-6 p-5 pt-6">
              <span className="retro-panel__label">RENDER STATUS</span>
              <div className="relative z-10">
                <div className="mb-3 flex items-center justify-between">
                  <div className="flex items-center gap-3">
                    <p className="font-retro text-lg tracking-[0.18em] text-phosphor-text">
                      {renderProgress.status === "rendering"
                        ? "RENDERING..."
                        : renderProgress.status === "complete"
                          ? "RENDER COMPLETE"
                          : `STATUS: ${renderProgress.status.toUpperCase()}`}
                    </p>
                    {renderProgress.status === "rendering" && (
                      <span
                        className={clsx(
                          "gpu-active-indicator",
                          !renderProgress.gpu_active && "gpu-active-indicator--cpu"
                        )}
                        title={
                          renderProgress.gpu_active
                            ? "Encoding on the GPU (NVENC)"
                            : "Encoding on the CPU (libx264)"
                        }
                      >
                        <span className="gpu-active-indicator__light" />
                        {renderProgress.gpu_active
                          ? "GPU ENCODING ACTIVE"
                          : "CPU ENCODING ACTIVE"}
                      </span>
                    )}
                  </div>
                  <span className="font-retro text-2xl text-magenta-text/90">
                    {Math.round(renderProgress.progress)}%
                  </span>
                </div>
                <div className="retro-progress h-3">
                  <div
                    className={clsx(
                      "h-full transition-all",
                      renderProgress.status === "complete"
                        ? "retro-progress__bar !bg-status-ok"
                        : renderProgress.status === "error"
                          ? "retro-progress__bar !bg-status-error"
                          : "retro-progress__bar"
                    )}
                    style={{ width: `${renderProgress.progress}%` }}
                  />
                </div>
                {renderProgress.status === "error" && renderProgress.error_message ? (
                  <p className="type-body mt-3 !text-status-error">{renderProgress.error_message}</p>
                ) : null}
                {renderProgress.status === "rendering" && (
                  <div className="mt-4 flex items-center justify-between gap-4">
                    <p className="type-body">
                      Estimated time 12 minutes. So this should take about 5 or 10 minutes.
                    </p>
                    <button
                      onClick={handleCancelRender}
                      className="crt-action retro-button-danger inline-flex shrink-0 items-center gap-2 px-3 py-1.5"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                      <span className="crt-action__label type-label" data-text="CANCEL">CANCEL</span>
                    </button>
                  </div>
                )}
                {renderProgress.status === "complete" && renderProgress.output_path && (
                  <div className="mt-4 flex flex-wrap gap-3">
                    <a
                      href={renderProgress.output_path}
                      target="_blank"
                      className="crt-action retro-button-secondary inline-flex items-center gap-2 px-4 py-2 font-retro text-lg tracking-[0.16em]"
                      rel="noreferrer"
                    >
                      <Play className="h-3.5 w-3.5" />
                      <span className="crt-action__label" data-text="WATCH">
                        WATCH
                      </span>
                    </a>
                    <Link
                      to="/power-hours"
                      className="crt-action retro-button-secondary inline-flex items-center gap-2 px-4 py-2 font-retro text-lg tracking-[0.16em]"
                    >
                      <span className="crt-action__label" data-text="OPEN TAPE SHELF">
                        OPEN TAPE SHELF
                      </span>
                    </Link>
                  </div>
                )}
              </div>
            </div>
          )}

          {cleanup && !rendering ? (
            <div className="osd-notice osd-notice--warn mb-6" role="status">
              <p className="osd-notice__title">
                TRIMMING CLIPS {Math.min(cleanup.done + 1, cleanup.total)} OF {cleanup.total}
              </p>
              <p className="type-body mt-1 !text-inherit">
                Your tape is finished and on the shelf. The full videos are being cut down to your ranges to free up
                space. You can render again when this is done.
              </p>
            </div>
          ) : null}

          {sourceClips.length > 0 && !rendering && !cleanup ? (
            <div className="osd-notice osd-notice--warn mb-6">
              <p className="osd-notice__title">CHECK THE PICKS</p>
              <p className="type-body mt-1 !text-inherit">
                {sourceClips.length} clip{sourceClips.length === 1 ? " has" : "s have"} a range pre-selected on the full
                video (the AI&apos;s pick, or one you saved). Open REVIEW CLIPS to check each one and drag the window
                wherever you like: OK, NEXT moves you through them. Rendering trims them to these ranges.
                {aiIntro ? " The AI also wrote the INTRO title card below: check its title too." : ""}
              </p>
            </div>
          ) : null}

          {hasAiTransitions ? (
            <div className="retro-panel retro-panel--labeled mb-6 p-5 pt-6">
              <span className="retro-panel__label retro-panel__label--pink">AI TRANSITIONS</span>
              <div className="relative z-10">
                <AiTransitionReview
                  projectId={projectId}
                  powerHourPrompt={project.description}
                  transitionPrompt={transitionPrompt}
                  onTransitionPromptChange={setTransitionPrompt}
                  drinkText={drinkText}
                  onDrinkTextChange={setDrinkText}
                  count={4}
                  sources="both"
                />
              </div>
            </div>
          ) : null}

          {/* Intro title card (before song 1) */}
          <IntroBuilder
            projectId={projectId}
            projectName={project.name}
            onIntroChange={(intro) => setAiIntro(intro?.origin === "ai")}
          />

          {/* Shot notification (changeover) builder */}
          <ChangeoverBuilder projectId={projectId} />

          <RenderSettingsPanel projectId={projectId} onSaved={() => setSettingsSaves((count) => count + 1)} />

          {project.clips.length > 0 ? (
            <TapeOverview
              clips={project.clips}
              seconds={tapeSeconds}
              checked={project.clips.filter((clip) => checkedIds.includes(clip.id)).length}
              canUndo={undoOrder !== null}
              previewBusy={preview?.status === "building"}
              onReorder={handleArrange}
              onUndo={handleUndoOrder}
              onPreview={() => void handlePreview("opening")}
              onOpenClip={(clip) => {
                setActiveTab("timeline");
                void flushDrafts();
                setExpandedClipId(clip.id);
              }}
            />
          ) : null}

          <div className="mb-5 max-w-xl">
            <SegmentedControl
              label="Project section"
              value={activeTab}
              onChange={setActiveTab}
              options={[
                { value: "search", label: "SEARCH & ADD" },
                { value: "timeline", label: `REVIEW CLIPS (${project.clips.length})`, pink: true },
              ]}
            />
          </div>

          {activeTab === "search" && (
            <div>
          {replacing ? (
            <div className="osd-notice osd-notice--warn mb-4 flex flex-wrap items-center gap-3">
              <div className="min-w-0 flex-1">
                <p className="osd-notice__title">SWAPPING A VIDEO</p>
                <p className="type-body mt-1 !text-inherit">
                  Pick the upload that replaces {replacing.source_title}
                  {replacing.source_height ? ` (${replacing.source_height}p)` : ""}. It keeps its place in the order.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setReplacing(null)}
                className="crt-action retro-button-ghost inline-flex items-center gap-2 px-3 py-2"
              >
                <X className="h-4 w-4" />
                <span className="crt-action__label type-label" data-text="KEEP IT">KEEP IT</span>
              </button>
            </div>
          ) : null}
          <form
            onSubmit={(event) => {
              event.preventDefault();
              void runSearch(searchQuery);
            }}
            className="mb-2 flex gap-2"
          >
            <input
              type="text"
              className="retro-input w-full px-4 py-3 font-mono text-sm tracking-[0.12em]"
              placeholder={musicOnly ? "Search for music videos..." : "Search YouTube..."}
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
            />
            <button
              type="submit"
              disabled={searching}
              className="crt-action retro-button-primary inline-flex shrink-0 items-center gap-2 px-4 py-3 font-retro text-lg tracking-[0.16em] disabled:cursor-not-allowed disabled:opacity-40"
            >
              {searching ? (
                <Spinner className="h-4 w-4" />
              ) : (
                <Search className="h-4 w-4" />
              )}
              <span className="crt-action__label" data-text="SEARCH">
                SEARCH
              </span>
            </button>
          </form>

          <label className="mb-4 inline-flex items-center gap-2.5">
            <button
              type="button"
              onClick={() => setMusicOnly((current) => !current)}
              role="switch"
              aria-checked={musicOnly}
              className={[
                "relative inline-flex h-5 w-9 shrink-0 items-center border transition-colors",
                musicOnly
                  ? "border-phosphor/40 bg-phosphor/15"
                  : "border-magenta-soft/40 bg-magenta-soft/10",
              ].join(" ")}
            >
              <span
                className={[
                  "inline-block h-3 w-3 transform bg-current transition-transform",
                  musicOnly ? "translate-x-[19px] text-phosphor" : "translate-x-1 text-magenta-soft",
                ].join(" ")}
              />
            </button>
            <span className="font-mono text-sm tracking-[0.08em] text-phosphor-text/70">
              Music videos only
            </span>
          </label>

          {searchResults.length > 0 && (
            <div className="tracklist retro-panel--labeled mb-6 pt-2">
              <span className="retro-panel__label">SEARCH RESULTS</span>
              {searchResults.map((result) => (
                <SearchResultCard
                  key={result.youtube_id}
                  result={result}
                  alreadyAdded={project.clips.some((clip) => clip.youtube_id === result.youtube_id)}
                  busy={addingIds.includes(result.youtube_id)}
                  swap={replacing !== null}
                  onAdd={() => void (replacing ? handleReplace(result) : handleAddClip(result, musicOnly))}
                  badgeLabel={result.match_score > 0 ? `Score ${result.match_score.toFixed(1)}` : ""}
                />
              ))}
            </div>
          )}
          {searchedFor && !searching && searchResults.length === 0 ? (
            <p className="retro-panel type-body mb-6 px-4 py-4">
              Nothing else found for &quot;{searchedFor}&quot;. Try fewer words
              {musicOnly ? ", or switch off Music videos only" : ""}.
            </p>
          ) : null}

          <div className={clsx("mb-6", replacing && "hidden")}>
            <div className="mb-3 flex items-center justify-between">
              <div>
                <p className="font-retro text-lg tracking-[0.18em] text-zinc-200">RECOMMENDED NEXT PICKS</p>
                <p className="type-body">
                  Suggestions update from the artists already showing up in this project.
                </p>
              </div>
              {loadingRecommendations && (
                <div className="font-retro text-lg tracking-[0.16em] text-phosphor-text/70">
                  <Spinner className="inline h-3.5 w-3.5" /> Refreshing
                </div>
              )}
            </div>

            {recommendedResults.length > 0 ? (
              <div className="tracklist">
                {recommendedResults.map((result) => (
                  <SearchResultCard
                    key={`rec-${result.youtube_id}`}
                    result={result}
                    alreadyAdded={project.clips.some((clip) => clip.youtube_id === result.youtube_id)}
                    busy={addingIds.includes(result.youtube_id)}
                    onAdd={() => void handleAddClip(result, false)}
                    badgeLabel="Recommended"
                    subcopy={result.recommendation_reason}
                  />
                ))}
              </div>
            ) : (
              <div className="retro-panel px-4 py-4 type-body">
                Add a few videos and this section will start surfacing more picks from the same artists.
              </div>
            )}
          </div>
            </div>
          )}

          {activeTab === "timeline" && (
            <div className="space-y-3">
              {project.clips.length === 0 ? (
                <div className="retro-panel px-6 py-16 text-center">
                  <CrtStaticText
                    as="p"
                    text="NO CLIPS YET"
                    textClassName="font-retro text-3xl tracking-[0.2em] text-magenta-soft/85"
                  />
                  <p className="mt-4 type-body">
                    Search and add videos to begin the review flow.
                  </p>
                </div>
              ) : (
                <DndContext
                  sensors={dndSensors}
                  collisionDetection={closestCenter}
                  onDragStart={() => {
                    dragging.current = true;
                  }}
                  onDragCancel={() => {
                    dragging.current = false;
                  }}
                  onDragEnd={handleDragEnd}
                >
                  <SortableContext items={project.clips.map((c) => c.id)} strategy={verticalListSortingStrategy}>
                    <div className="tracklist">
                      {project.clips.map((clip, index) => (
                        <ClipReviewCard
                          key={clip.id}
                          clip={clip}
                          index={index}
                          expanded={expandedClipId === clip.id}
                          checked={checkedIds.includes(clip.id)}
                          analysis={
                            analysisByClip[clip.id]?.media === clip.preview_url
                              ? analysisByClip[clip.id].analysis
                              : undefined
                          }
                          draft={draftRanges[clip.id]}
                          loadingAnalysis={loadingAnalysis[clip.id] ?? false}
                          saveState={saveStates[clip.id]}
                          committing={committingClipIds[clip.id] ?? false}
                          notice={clipNotices[clip.id] ?? ""}
                          previewBusy={preview?.status === "building"}
                          onExpand={() => handleExpandClip(clip)}
                          onDelete={() => void handleDeleteClip(clip)}
                          onRetry={() => void handleRetry(clip)}
                          onReplace={() => handleFindReplacement(clip)}
                          onCommit={() => void handleCommitSelection(clip)}
                          onDraftChange={(range) => changeDraft(clip, range)}
                          onTitleChange={(title, artist) =>
                            void handleTextChange(clip, { display_title: title, display_artist: artist })
                          }
                          onKindChange={(kind) => void handleTextChange(clip, { kind })}
                          onPreviewJoin={() => void handlePreview("join", clip.id)}
                          onApprove={() => void handleApprove(clip)}
                        />
                      ))}
                    </div>
                  </SortableContext>
                </DndContext>
              )}
            </div>
          )}

        {problem ? (
          <div
            role="alert"
            className="osd-notice osd-notice--error !fixed inset-x-4 bottom-20 z-50 mx-auto flex max-w-xl items-start gap-3 !bg-[#1a0808] md:bottom-6"
          >
            <p className="type-body min-w-0 flex-1 !text-inherit">{problem}</p>
            <button onClick={() => setProblem("")} className="icon-button shrink-0" aria-label="Dismiss">
              <X className="h-4 w-4" />
            </button>
          </div>
        ) : null}
        {preview ? <PreviewPlayer preview={preview} onClose={closePreview} /> : null}
      </div>
    </StudioPage>
  );
}

function SearchResultCard({
  result,
  alreadyAdded,
  busy,
  swap = false,
  onAdd,
  badgeLabel,
  subcopy,
}: {
  result: SearchResult;
  alreadyAdded: boolean;
  busy: boolean;
  /** Picking a replacement for a clip instead of adding one. */
  swap?: boolean;
  onAdd: () => void;
  badgeLabel?: string;
  subcopy?: string;
}) {
  const sourceLabel = formatSearchSourceLabel(result.search_source);
  const label = alreadyAdded ? "ADDED" : swap ? "SWAP IN" : "ADD";
  const Icon = swap ? Replace : Download;

  return (
    <div className="tracklist-row">
      <img
        src={result.thumbnail}
        alt={result.title}
        className="h-12 w-20 shrink-0 object-cover ring-1 ring-phosphor/10 sm:h-16 sm:w-28"
      />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <p className="truncate font-retro text-lg tracking-[0.12em] text-magenta-text">{result.title}</p>
          {badgeLabel ? <span className="retro-chip retro-chip--info">{badgeLabel}</span> : null}
          {sourceLabel ? <span className="retro-chip retro-chip--pink">{sourceLabel}</span> : null}
          {result.definition === "sd" ? (
            <span className="retro-chip retro-chip--error" title="Low resolution: it will look soft on a TV">
              SD ONLY
            </span>
          ) : null}
        </div>
        <p className="type-body">
          {result.artist}
          {result.duration && ` · ${result.duration}`}
        </p>
        {subcopy ? <p className="mt-1 type-body">{subcopy}</p> : null}
      </div>
      <button
        onClick={onAdd}
        disabled={alreadyAdded || busy}
        className="crt-action retro-button-primary inline-flex shrink-0 items-center gap-2 px-4 py-2 font-retro text-lg tracking-[0.16em] disabled:cursor-not-allowed disabled:opacity-40"
      >
        {busy ? <Spinner className="h-3.5 w-3.5" /> : <Icon className="h-3.5 w-3.5" />}
        <span className="crt-action__label" data-text={label}>
          {label}
        </span>
      </button>
    </div>
  );
}
