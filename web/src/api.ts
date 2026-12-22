export interface SteamApp {
  app_id: number;
  name: string;
}

export interface SaveFile {
  file_id: number;
  filename: string;
  path: string;
}

export interface SaveFileInfo extends SaveFile {
  app_id: number;
  versions: { version_num: number; saved_at: string }[];
}

export interface DownloadProgress {
  total_games: number;
  completed_games: number;
  current_game: string | null;
  current_file: string | null;
}

export type DownloaderStatus = { disabled?: true } & (
  | { running: true; pid?: number; progress?: DownloadProgress }
  | { running: false; next_run_at?: string; last_error?: { code: number; message: string; occurred_at: string } }
);

export interface SteamSessionStatus {
  status: "not_logged_in" | "expired" | "refreshed" | "signed_in" | "unavailable" | "skipped";
}

export interface LogChunk {
  text: string;
  file_id: string;
  offset: number;
  reset: boolean;
  more: boolean;
}

export interface Settings {
  save_dir: string;
  rotation: number;
  log_level: number;
  mode: "" | "include" | "exclude";
  app_ids: number[];
  notify_if_no_change: boolean;
  notifier: "" | "discord" | "script";
  webhook: string;
  path: string;
  level: number;
}

export async function apiFetch(url: URL | string, options?: RequestInit): Promise<Response> {
  const response = await fetch(url, { ...options, cache: "no-store" });
  if (response.headers.get("X-SCSD-Web-Auth") === "required") location.replace(`./login${location.hash}`);
  return response;
}

export async function getJson<T>(url: URL | string, signal?: AbortSignal): Promise<T> {
  const response = await apiFetch(url, { signal });
  if (!response.ok) throw new Error(`Request failed (${response.status})`);
  return response.json();
}

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
