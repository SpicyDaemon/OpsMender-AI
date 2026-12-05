"use client";

import { useCallback, useEffect, useState } from "react";
import { listBotConnectors, listRoutingChannels } from "@/lib/api";
import type { BotConnectorResponse, RoutingChannel } from "@/lib/types";
import { useAuth } from "@/context/auth";
import { notificationPlatformIcon } from "@/lib/brand-icons";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import {
  BotConnectorSection,
  ConfigPageSkeleton,
  PLATFORM_LABELS,
} from "@/components/config/ConfigSections";

export function NotificationChannelsPage({ embedded = false }: { embedded?: boolean }) {
  const { user } = useAuth();
  const canEdit = user?.role === "admin";

  return (
    <div className={embedded ? "space-y-4" : "mx-auto max-w-5xl space-y-6"}>
      {!embedded && (
        <div>
        <h1 className="text-xl font-bold text-fg-primary sm:text-2xl">
          Notification Channels
        </h1>
        <p className="mt-1 text-sm text-fg-secondary">
          Configure workspace-level channels OpsMender can use to reach people:
          Slack, Discord, Email, SMS, Telegram, WhatsApp, Signal, and custom
          adapters. Personal routing now lives in Paging & On-call →
          Notifications.
        </p>
        </div>
      )}
      {canEdit ? <ManagedChannels /> : <ChannelList />}
    </div>
  );
}

/** The admin's management view, on the admin-only channel list. A list that
 *  could not be loaded says so, with a retry, rather than showing no
 *  channels. */
function ManagedChannels() {
  const [connectors, setConnectors] = useState<BotConnectorResponse[] | null>(null);
  const [loadError, setLoadError] = useState("");

  const reload = useCallback(async () => {
    try {
      const r = await listBotConnectors();
      setConnectors(r.items);
      setLoadError("");
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    void Promise.resolve().then(reload);
  }, [reload]);

  if (loadError) {
    return (
      <div
        role="alert"
        className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border-subtle bg-bg-base px-4 py-6 text-sm text-fg-secondary"
      >
        <span>Notification channels could not be loaded: {loadError}</span>
        <Button
          variant="secondary"
          size="sm"
          onClick={() => {
            setLoadError("");
            setConnectors(null);
            void reload();
          }}
        >
          Retry
        </Button>
      </div>
    );
  }
  if (connectors === null) return <ConfigPageSkeleton />;
  return (
    <BotConnectorSection connectors={connectors} onReload={reload} canEdit />
  );
}

/** Everyone else sees each channel's name, platform and whether it is
 *  enabled, from the list any member may read (M1-189). */
function ChannelList() {
  const [channels, setChannels] = useState<RoutingChannel[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    listRoutingChannels()
      .then((r) => {
        if (!cancelled) setChannels(r.items);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (failed) {
    return (
      <div className="rounded-lg border border-border-subtle bg-bg-base px-4 py-6 text-sm text-fg-secondary">
        Notification channels could not be loaded. Reload the page to try
        again.
      </div>
    );
  }
  if (channels === null) return <ConfigPageSkeleton />;

  return (
    // The page or tab around it carries the heading; this adds no second one.
    <div className="space-y-4">
      <div className="text-sm text-fg-secondary">
        <p>Workspace-level channels you can route your pages to in My Routing.</p>
        <p>Admin role required to manage notification channels.</p>
      </div>
      {channels.length === 0 ? (
        <div className="rounded-lg border border-dashed border-border-subtle bg-bg-elevated px-4 py-6 text-sm text-fg-secondary">
          No notification channels yet. An admin adds them here.
        </div>
      ) : (
        <ul className="divide-y divide-border-subtle rounded-xl border border-border-subtle bg-bg-panel">
          {channels.map((channel) => (
            <li
              key={channel.id}
              className={`flex flex-wrap items-center gap-2 px-4 py-3 text-sm ${
                channel.is_enabled ? "" : "opacity-70"
              }`}
            >
              {notificationPlatformIcon(channel.platform, 14)}
              <span className="font-medium text-fg-primary">{channel.name}</span>
              <Badge>{PLATFORM_LABELS[channel.platform] ?? channel.platform}</Badge>
              <Badge variant={channel.is_enabled ? "resolved" : "closed"}>
                {channel.is_enabled ? "Enabled" : "Disabled"}
              </Badge>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
