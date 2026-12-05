/**
 * Session Orchestration overview - renders per-model occupancy, the queue,
 * and running sessions from the orchestration API.
 */

import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { OrchestrationOverview } from "@/lib/types";

const { overview } = vi.hoisted(() => {
  const overview: OrchestrationOverview = {
  models: [
    {
      model_config_id: "m1",
      name: "Fast Haiku",
      provider: "anthropic",
      model_id: "claude-haiku-4-5",
      max_concurrent_sessions: 2,
      running: 2,
    },
    {
      model_config_id: "m2",
      name: "Strong Opus",
      provider: "anthropic",
      model_id: "claude-opus-4-8",
      max_concurrent_sessions: null,
      running: 1,
    },
  ],
  active_sessions: [
    {
      session_id: "s1",
      incident_id: "i1",
      incident_title: "AWS Critical outage",
      priority: "P0",
      status: "active",
      tier: 1,
      model_config_id: "m2",
      model_name: "Strong Opus",
      queued_at: null,
      queue_expires_at: null,
      queue_reason: null,
      queue_rank: null,
      force_started: false,
      started_at: new Date().toISOString(),
    },
  ],
  queued_sessions: [
    {
      session_id: "s2",
      incident_id: "i2",
      incident_title: "AWS Moderate latency",
      priority: "P1",
      status: "queued",
      tier: 2,
      model_config_id: null,
      model_name: null,
      queued_at: new Date().toISOString(),
      queue_expires_at: new Date(Date.now() + 600000).toISOString(),
      queue_reason: "All models at capacity",
      queue_rank: null,
      force_started: false,
      started_at: new Date().toISOString(),
    },
  ],
  active_total: 1,
  queued_total: 1,
  };
  return { overview };
});

vi.mock("@/lib/api", () => ({
  getSessionOrchestration: vi.fn().mockResolvedValue(overview),
  purgeSessionQueue: vi.fn().mockResolvedValue({ cancelled: 0 }),
  cancelQueuedSession: vi.fn().mockResolvedValue({ cancelled: true }),
  reprioritizeQueuedSession: vi.fn().mockResolvedValue({ queue_rank: -1 }),
  forceStartQueuedSession: vi.fn().mockResolvedValue({}),
}));

vi.mock("@/context/auth", () => ({
  useAuth: () => ({ user: { role: "admin" } }),
}));

import { getSessionOrchestration } from "@/lib/api";
import OrchestrationPage from "@/app/dashboard/orchestration/page";

describe("Session Orchestration page", () => {
  beforeEach(() => {
    vi.mocked(getSessionOrchestration).mockClear();
  });

  it("renders model occupancy, the queue, and running sessions", async () => {
    render(<OrchestrationPage />);

    await waitFor(() =>
      expect(screen.getAllByTestId("model-capacity-row").length).toBe(2),
    );

    // Occupancy text: capped model shows 2/2, unlimited shows 1/∞.
    expect(screen.getByText("2/2")).toBeTruthy();
    expect(screen.getByText("1/∞")).toBeTruthy();

    // Queue + running rows.
    expect(screen.getByTestId("queued-session-row")).toBeTruthy();
    expect(screen.getByText("All models at capacity")).toBeTruthy();
    expect(screen.getByTestId("active-session-row")).toBeTruthy();
    expect(screen.getByText("AWS Critical outage")).toBeTruthy();
  });

  it("refreshes on focus without clearing loaded rows", async () => {
    render(<OrchestrationPage />);

    await waitFor(() =>
      expect(screen.getByText("AWS Critical outage")).toBeTruthy(),
    );
    const callsAfterInitialLoad = vi.mocked(getSessionOrchestration).mock.calls.length;

    act(() => {
      window.dispatchEvent(new Event("focus"));
    });

    await waitFor(() =>
      expect(vi.mocked(getSessionOrchestration).mock.calls.length).toBeGreaterThan(
        callsAfterInitialLoad,
      ),
    );
    expect(screen.getByText("AWS Critical outage")).toBeTruthy();
    expect(screen.getByTestId("queued-session-row")).toBeTruthy();
  });

  it("says what a missing model, priority, or queue reason means instead of None", async () => {
    vi.mocked(getSessionOrchestration).mockResolvedValueOnce({
      ...overview,
      active_sessions: [
        {
          ...overview.active_sessions[0],
          session_id: "s3",
          incident_title: "Session with no saved model",
          priority: null,
          status: "awaiting_approval",
          model_config_id: null,
          model_name: null,
        },
      ],
      queued_sessions: [
        {
          ...overview.queued_sessions[0],
          session_id: "s4",
          incident_title: "Queued with no reason",
          priority: null,
          queue_reason: null,
        },
      ],
    });

    render(<OrchestrationPage />);

    const activeRow = await screen.findByTestId("active-session-row");
    expect(within(activeRow).getByText("Session with no saved model")).toBeTruthy();
    expect(within(activeRow).getByText("Not assigned")).toBeTruthy();
    expect(within(activeRow).getByText("Not set")).toBeTruthy();
    expect(activeRow.textContent).not.toMatch(/\bNone\b/);

    const queuedRow = screen.getByTestId("queued-session-row");
    expect(within(queuedRow).getByText("Queued with no reason")).toBeTruthy();
    expect(within(queuedRow).getByText("Not recorded")).toBeTruthy();
    expect(within(queuedRow).getByText("Not set")).toBeTruthy();
    expect(queuedRow.textContent).not.toMatch(/\bNone\b/);

    expect(document.body.textContent).not.toMatch(/\bNone\b/);
  });
});
