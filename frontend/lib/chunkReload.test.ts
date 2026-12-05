import { afterEach, describe, expect, it, vi } from "vitest";

import {
  isChunkLoadError,
  RELOAD_WINDOW_MS,
  reloadOnceForChunkError,
} from "@/lib/chunkReload";

function chunkError(message: string, name = "ChunkLoadError"): Error {
  const error = new Error(message);
  error.name = name;
  return error;
}

function memoryStorage() {
  const items = new Map<string, string>();
  return {
    getItem: (key: string) => items.get(key) ?? null,
    setItem: (key: string, value: string) => void items.set(key, value),
  };
}

const T0 = Date.parse("2026-12-05T12:00:00.000Z");

describe("isChunkLoadError", () => {
  it("knows a chunk load error by its name", () => {
    expect(isChunkLoadError(chunkError("anything"))).toBe(true);
  });

  it("knows the messages the bundlers write, whatever the name", () => {
    for (const message of [
      "Failed to load chunk /_next/static/chunks/07sorpkmktryc.js from module 4821",
      "Failed to load chunk /_next/static/chunks/07sorpkmktryc.js",
      "Loading chunk 217 failed.\n(error: http://localhost:8000/_next/static/chunks/217.js)",
      "Loading CSS chunk 34 failed.",
    ]) {
      expect(isChunkLoadError(chunkError(message, "Error")), message).toBe(true);
    }
  });

  it("leaves other errors alone", () => {
    expect(isChunkLoadError(new Error("Request failed with status 500"))).toBe(false);
    expect(isChunkLoadError(new TypeError("x is undefined"))).toBe(false);
    expect(isChunkLoadError("Failed to load chunk")).toBe(false);
    expect(isChunkLoadError(null)).toBe(false);
    expect(isChunkLoadError(undefined)).toBe(false);
  });
});

describe("reloadOnceForChunkError", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.sessionStorage.clear();
  });

  it("reloads on a chunk load error", () => {
    const reload = vi.fn();
    const reloaded = reloadOnceForChunkError(
      chunkError("Failed to load chunk /_next/static/chunks/a.js", "Error"),
      { storage: memoryStorage(), path: "/dashboard/approvals", now: T0, reload },
    );
    expect(reloaded).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("does not reload the same page a second time within the window", () => {
    const storage = memoryStorage();
    const reload = vi.fn();
    const env = { storage, path: "/dashboard/approvals", reload };
    const error = chunkError("Loading chunk 3 failed.");

    expect(reloadOnceForChunkError(error, { ...env, now: T0 })).toBe(true);
    expect(
      reloadOnceForChunkError(error, { ...env, now: T0 + RELOAD_WINDOW_MS - 1 }),
    ).toBe(false);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("reloads again after the window, or for another page", () => {
    const storage = memoryStorage();
    const reload = vi.fn();
    const error = chunkError("Failed to load chunk /_next/static/chunks/a.js");

    reloadOnceForChunkError(error, { storage, reload, path: "/a", now: T0 });
    expect(
      reloadOnceForChunkError(error, { storage, reload, path: "/b", now: T0 + 1 }),
    ).toBe(true);
    expect(
      reloadOnceForChunkError(error, {
        storage,
        reload,
        path: "/b",
        now: T0 + 1 + RELOAD_WINDOW_MS,
      }),
    ).toBe(true);
    expect(reload).toHaveBeenCalledTimes(3);
  });

  it("does not reload for an ordinary error", () => {
    const storage = memoryStorage();
    const reload = vi.fn();
    expect(
      reloadOnceForChunkError(new Error("Request failed with status 500"), {
        storage,
        reload,
        path: "/dashboard",
        now: T0,
      }),
    ).toBe(false);
    expect(reload).not.toHaveBeenCalled();
    expect(storage.getItem("opsmender:chunk-reload")).toBeNull();
  });

  it("does not reload when session storage cannot be used", () => {
    const reload = vi.fn();
    const error = chunkError("Failed to load chunk /_next/static/chunks/a.js");
    const throwing = {
      getItem: () => {
        throw new DOMException("denied", "SecurityError");
      },
      setItem: () => {
        throw new DOMException("denied", "SecurityError");
      },
    };
    expect(
      reloadOnceForChunkError(error, { storage: throwing, path: "/a", now: T0, reload }),
    ).toBe(false);

    vi.spyOn(window, "sessionStorage", "get").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });
    expect(reloadOnceForChunkError(error, { path: "/a", now: T0, reload })).toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });

  it("uses the tab's session storage and treats a garbled marker as none", () => {
    const reload = vi.fn();
    const error = chunkError("Failed to load chunk /_next/static/chunks/a.js");
    window.sessionStorage.setItem("opsmender:chunk-reload", "{not json");

    expect(reloadOnceForChunkError(error, { path: "/a", now: T0, reload })).toBe(true);
    expect(reloadOnceForChunkError(error, { path: "/a", now: T0 + 5, reload })).toBe(
      false,
    );
    expect(reload).toHaveBeenCalledTimes(1);
  });
});
