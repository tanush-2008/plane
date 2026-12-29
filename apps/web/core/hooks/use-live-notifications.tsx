// Copyright (c) 2023-present Plane Software, Inc. and contributors
// SPDX-License-Identifier: AGPL-3.0-only
// See the LICENSE file for details.

import { useEffect, useRef } from "react";
import { LIVE_BASE_PATH, LIVE_BASE_URL } from "@plane/constants";
import { TOAST_TYPE, setToast } from "@plane/propel/toast";
import { useWorkspaceNotifications } from "@/hooks/store/notifications";
import { isFcmTokenActiveLocally, isPushSupported, syncExistingPushRegistration } from "@/lib/push-notifications";
import type { TRealtimeNotificationEvent } from "@/services/workspace-notification.service";

const INITIAL_RECONNECT_MS = 1500;
const MAX_RECONNECT_MS = 30000;

function buildNotificationSocketUrl(): string | null {
  if (typeof window === "undefined") return null;
  try {
    const base = LIVE_BASE_URL?.trim() || window.location.origin;
    const url = new URL(base);
    url.protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const livePath = (LIVE_BASE_PATH || "/live").replace(/\/+$/, "");
    url.pathname = `${livePath}/notifications/`;
    return url.toString();
  } catch {
    return null;
  }
}

function formatNotificationToast(event: TRealtimeNotificationEvent) {
  const issue = event.issue;
  const issueCode =
    issue?.identifier && issue?.sequence_id !== undefined && issue?.sequence_id !== null
      ? `${issue.identifier}-${issue.sequence_id}`
      : null;
  const title = issueCode
    ? `New update on ${issueCode}`
    : event.is_mentioned
      ? "You were mentioned"
      : "New notification";
  const body = issue?.name ? `${issue.name} — ${event.title || "Updated"}` : event.title || "Check your notifications.";
  return { title, body };
}

export function useLiveNotifications(userId: string | undefined) {
  const { handleRealtimeNotification, setRealtimeConnectionState } = useWorkspaceNotifications();
  const reconnectTimerRef = useRef<number | null>(null);
  const backoffRef = useRef(INITIAL_RECONNECT_MS);
  const unmountedRef = useRef(false);

  useEffect(() => {
    unmountedRef.current = false;

    if (!userId) {
      setRealtimeConnectionState("disconnected");
      return;
    }

    const deliverLiveEvent = (event: TRealtimeNotificationEvent) => {
      const accepted = handleRealtimeNotification(event);
      if (!accepted) return;

      const { title, body } = formatNotificationToast(event);
      setToast({
        id: `live-${event.id}`,
        type: TOAST_TYPE.INFO,
        title,
        message: body,
        actionItems: event.url ? (
          <button
            type="button"
            onClick={() => {
              if (event.url) window.location.assign(event.url);
            }}
            className="text-body-xs-medium text-accent-primary hover:underline"
          >
            View
          </button>
        ) : undefined,
      });

      if (
        typeof document !== "undefined" &&
        document.hidden &&
        isPushSupported() &&
        Notification.permission === "granted" &&
        !isFcmTokenActiveLocally()
      ) {
        try {
          const browserNotif = new Notification(title, {
            body,
            tag: event.id,
            icon: "/icons/icon-192x192.png",
          });
          browserNotif.onclick = () => {
            window.focus();
            if (event.url) window.location.assign(event.url);
          };
        } catch {
          // Ignore browser Notification fallback failure.
        }
      }
    };

    syncExistingPushRegistration(deliverLiveEvent);

    const wsUrl = buildNotificationSocketUrl();
    if (!wsUrl) return;

    let socket: WebSocket | null = null;
    let closedManually = false;

    const connect = () => {
      if (unmountedRef.current || closedManually) return;
      setRealtimeConnectionState("connecting");

      try {
        socket = new WebSocket(wsUrl);
      } catch {
        setRealtimeConnectionState("disconnected");
        return;
      }

      socket.onopen = () => {
        backoffRef.current = INITIAL_RECONNECT_MS;
        setRealtimeConnectionState("connected");
      };

      socket.onmessage = (msg) => {
        try {
          const packet = JSON.parse(String(msg.data)) as {
            type?: string;
            data?: TRealtimeNotificationEvent;
          };
          if (packet?.type === "notification.created" && packet.data) {
            deliverLiveEvent(packet.data);
          }
        } catch {
          // Ignore malformed server frames.
        }
      };

      socket.onclose = (ev) => {
        setRealtimeConnectionState("disconnected");
        if (unmountedRef.current || closedManually || ev.code === 4401 || ev.code === 4403) {
          return;
        }
        const delay = backoffRef.current;
        backoffRef.current = Math.min(MAX_RECONNECT_MS, delay * 2);
        reconnectTimerRef.current = window.setTimeout(connect, delay);
      };

      socket.onerror = () => {
        socket?.close();
      };
    };

    connect();

    return () => {
      unmountedRef.current = true;
      closedManually = true;
      if (reconnectTimerRef.current !== null) {
        window.clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
      setRealtimeConnectionState("disconnected");
      socket?.close(1000, "Client unmounted");
    };
  }, [userId, handleRealtimeNotification, setRealtimeConnectionState]);
}
