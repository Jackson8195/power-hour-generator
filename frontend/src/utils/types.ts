export interface SearchResult {
  youtube_id: string;
  title: string;
  artist: string;
  thumbnail: string;
  duration: string;
  view_count: string;
  search_source: string;
  match_score: number;
  recommendation_reason: string;
}

export type ClipStatus = "pending" | "downloading" | "analyzing" | "ready" | "error";
export type RenderStatus = "queued" | "rendering" | "complete" | "error";

export interface Clip {
  id: number;
  project_id: number;
  position: number;
  source_title: string;
  source_artist: string;
  source_thumbnail: string;
  youtube_id: string;
  file_path: string;
  duration: number;
  start_time: number;
  end_time: number;
  suggested_start: number | null;
  bpm: number | null;
  energy: number | null;
  status: ClipStatus;
  preview_url: string;
  has_selection: boolean;
  file_missing: boolean;
}

export interface Project {
  id: number;
  name: string;
  description: string;
  clip_duration: number;
  transition_type: string;
  created_at: string;
  updated_at: string;
  clip_count: number;
}

export interface ProjectDetail extends Project {
  clips: Clip[];
}

export interface RenderProgress {
  render_id: number;
  status: RenderStatus;
  progress: number;
  output_path: string;
  error_message: string;
  gpu_active?: boolean;
}

export interface RenderLibraryEntry {
  render_id: number;
  project_id: number;
  project_name: string;
  output_url: string;
  /** The same file served as an attachment, so other devices save it. */
  download_url: string;
  size_bytes: number;
  completed_at: string | null;
}

export interface CastDevice {
  id: string;
  name: string;
  type: string;
  model: string;
}

export interface ClipHighlight {
  start: number;
  end: number;
  score: number;
  label: string;
}

export interface ClipAnalysis {
  clip_id: number;
  preview_url: string;
  duration: number;
  suggested_start: number;
  suggested_end: number;
  waveform: number[];
  highlights: ClipHighlight[];
}

export interface AutoGenerateProposalItem {
  slot_index: number;
  requested_title: string;
  requested_artist: string;
  youtube_id: string;
  title: string;
  artist: string;
  thumbnail: string;
  duration: string;
  resolution_source: string;
  reason: string;
  status: "resolved" | "unresolved";
  kind: "song" | "clip";
  // Slots sharing a youtube_id are different parts cut from one compilation video.
  segment_index?: number;
  segment_count?: number;
  /** Locked slots are never touched by REVISE or REPLACE. */
  locked?: boolean;
  /** Swapped in by the latest REVISE (shown as NEW). */
  revised?: boolean;
}

export type AutoGenerateMode = "music" | "videos" | "mixed";

export interface AutoGenerateProposal {
  mode: AutoGenerateMode;
  proposal_id: string;
  normalized_prompt: string;
  items: AutoGenerateProposalItem[];
  unresolved_count: number;
  expires_at: string;
  /** Every REVISE comment so far; they steer later swaps too. */
  notes?: string[];
  /** The list from before the latest REVISE can still be restored. */
  can_undo?: boolean;
}

export interface AutoGenerateApproval {
  project_id: number;
  job_id: string;
  clip_ids: number[];
}

export interface AutoGenerateProject {
  project_id: number;
  clip_ids: number[];
}

export interface AutoGenerateJobProgress {
  job_id: string;
  project_id: number;
  /** "review": every clip has the AI's pick saved; the user checks them and renders. */
  phase: "queued" | "processing" | "review" | "rendering" | "complete" | "error";
  progress: number;
  total_clips: number;
  processed_clips: number;
  current_step: string;
  current_title: string;
  current_artist: string;
  render_id: number | null;
  output_path: string;
  error_message: string;
  gpu_active?: boolean;
  updated_at: string;
}

export interface AutoGenerateProposalJobStart {
  proposal_job_id: string;
}

export interface AutoGenerateReplaceJobStart {
  replace_job_id: string;
}

export interface AutoGenerateReviseJobStart {
  revise_job_id: string;
}

export interface AutoGenerateProposalJobStatus {
  job_id: string;
  status: "pending" | "complete" | "error";
  error_message: string;
  proposal: AutoGenerateProposal | null;
  updated_at: string;
}

// ─── Changeover Clip ─────────────────────────────────────

export type ChangoverClipStatus = "pending" | "downloading" | "downloaded" | "ready" | "error";
export type ChangoverSourceType = "image_audio" | "youtube" | "youtube_audio" | "local_video";

export interface ChangoverClip {
  id: number;
  project_id: number;
  source_type: ChangoverSourceType;
  youtube_id: string;
  image_path: string;
  audio_path: string;
  raw_video_path: string;
  output_path: string;
  duration: number;
  trim_start: number;
  trim_end: number;
  status: ChangoverClipStatus;
  error_message: string;
  preview_url: string;
  raw_video_url: string;
}

// ─── Intro title card ────────────────────────────────────

export interface Intro {
  id: number;
  project_id: number;
  /** "ai" while it is still the AI build's draft; "manual" once the user edits it. */
  origin: "manual" | "ai";
  /** Off: kept, but renders skip it. */
  enabled: boolean;
  title: string;
  subtitle: string;
  /** A key of IntroCatalog.colors. */
  text_color: string;
  sound: string;
  hit_text: string;
  duration: number;
  status: "building" | "ready" | "error";
  error_message: string;
  preview_url: string;
}

export interface IntroCatalog {
  /** Color name -> "#RRGGBB". */
  colors: Record<string, string>;
  sounds: string[];
  words: string[];
  min_seconds: number;
  max_seconds: number;
  default_seconds: number;
  /** "" = no cue. */
  default_sound: string;
  /** "" = no call word: the countdown cuts straight to song 1. */
  default_word: string;
  default_subtitle: string;
  default_color: string;
}

export interface IntroSettings {
  title: string;
  subtitle: string;
  text_color: string;
  sound: string;
  hit_text: string;
  duration: number;
}

/** The AI generator's in-progress draft, shared by every device through the backend. */
export interface AiSessionState {
  prompt: string;
  mode: AutoGenerateMode;
  project_name: string;
  proposal_id: string;
  proposal_job_id: string;
  transition_mode: "default" | "ai" | "custom";
  ai_transition_count: number;
  ai_transition_sources: "cards" | "youtube" | "both";
  transition_project_id: number | null;
  transition_prompt: string;
  /** The call word for AI transitions ("" = no text). */
  drink_text: string;
  /** Open the power hour with an AI-written intro title card. */
  include_intro: boolean;
  /** A REVISE running on the playlist (either device follows it). */
  revise_job_id: string;
}

export interface AiSession {
  session: AiSessionState;
  version: number;
  updated_at: string;
  proposal: AutoGenerateProposal | null;
  active_job: AutoGenerateJobProgress | null;
}
