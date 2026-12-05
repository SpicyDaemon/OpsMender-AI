// A page from one build that asks for a script of that build after the app
// was replaced by another build gets a 404, and the bundler throws a
// ChunkLoadError. Reloading loads the current build. Reload at most once per
// page within RELOAD_WINDOW_MS, so a build that is really broken shows the
// error page instead of reloading for ever.

const MARKER_KEY = "opsmender:chunk-reload";
export const RELOAD_WINDOW_MS = 60_000;

// Turbopack: "Failed to load chunk /_next/static/chunks/x.js from module 1".
// Webpack: "Loading chunk 12 failed." and "Loading CSS chunk 12 failed.".
const CHUNK_MESSAGE = /Failed to load chunk|Loading (CSS )?chunk \S+ failed/i;

export function isChunkLoadError(error: unknown): boolean {
  if (typeof error !== "object" || error === null) return false;
  const { name, message } = error as { name?: unknown; message?: unknown };
  if (name === "ChunkLoadError") return true;
  return typeof message === "string" && CHUNK_MESSAGE.test(message);
}

type ReloadEnv = {
  storage?: Pick<Storage, "getItem" | "setItem">;
  path?: string;
  now?: number;
  reload?: () => void;
};

function readMarker(raw: string | null): { path?: unknown; at?: unknown } {
  try {
    const marker = JSON.parse(raw ?? "null");
    return typeof marker === "object" && marker !== null ? marker : {};
  } catch {
    return {};
  }
}

/** Reload the page for a chunk load error, once per page and window.
 *  Returns true when it reloads. Without session storage it cannot tell a
 *  second failure from the first, so it does not reload. */
export function reloadOnceForChunkError(
  error: unknown,
  env: ReloadEnv = {},
): boolean {
  if (!isChunkLoadError(error)) return false;
  const path = env.path ?? window.location.pathname;
  const now = env.now ?? Date.now();
  try {
    const storage = env.storage ?? window.sessionStorage;
    const last = readMarker(storage.getItem(MARKER_KEY));
    if (
      last.path === path &&
      typeof last.at === "number" &&
      now - last.at < RELOAD_WINDOW_MS
    ) {
      return false;
    }
    storage.setItem(MARKER_KEY, JSON.stringify({ path, at: now }));
  } catch {
    return false;
  }
  (env.reload ?? (() => window.location.reload()))();
  return true;
}
