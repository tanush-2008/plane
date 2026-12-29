// Copyright (c) 2023-present Plane Software, Inc. and contributors
// SPDX-License-Identifier: AGPL-3.0-only
// See the LICENSE file for details.

import type { Redis } from "ioredis";
import WebSocket from "ws";
import { logger } from "@plane/logger";
import { redisManager } from "@/redis";

const NOTIFICATION_REDIS_CHANNEL = "plane:notifications:live";
const MAX_SOCKETS_PER_USER = 10;
const HEARTBEAT_INTERVAL_MS = 30_000;

export interface RealtimeNotificationPayload {
  type?: string;
  id: string;
  workspace_id?: string | null;
  workspace_slug?: string | null;
  project_id?: string | null;
  receiver_id: string;
  entity_identifier?: string | null;
  entity_name?: string;
  title?: string;
  sender?: string;
  is_mentioned?: boolean;
  url?: string;
  created_at?: string;
}

/**
 * Bridges Redis pub/sub notification events from Django/Celery workers to
 * authenticated user WebSocket connections on `/live/notifications/`.
 */
export class NotificationHub {
  private static instance: NotificationHub | null = null;
  private subscriber: Redis | null = null;
  private socketsByUser = new Map<string, Set<WebSocket>>();
  private heartbeatTimer: NodeJS.Timeout | null = null;
  private initialized = false;

  private constructor() {}

  public static getInstance(): NotificationHub {
    if (!NotificationHub.instance) {
      NotificationHub.instance = new NotificationHub();
    }
    return NotificationHub.instance;
  }

  public async initialize(): Promise<void> {
    if (this.initialized) return;

    const baseClient = redisManager.getClient();
    if (!baseClient) {
      logger.warn("NOTIFICATION_HUB: Redis client unavailable; real-time push disabled.");
      return;
    }

    const sub = baseClient.duplicate();
    sub.on("error", (err) => {
      logger.error("NOTIFICATION_HUB: Redis subscriber error:", err);
    });
    sub.on("message", (channel: string, rawMessage: string) => {
      if (channel !== NOTIFICATION_REDIS_CHANNEL) return;
      this.handleRedisMessage(rawMessage);
    });

    await sub.subscribe(NOTIFICATION_REDIS_CHANNEL);
    this.subscriber = sub;
    this.initialized = true;

    this.heartbeatTimer = setInterval(() => {
      for (const userSockets of this.socketsByUser.values()) {
        for (const ws of userSockets) {
          if (ws.readyState === WebSocket.OPEN) {
            try {
              ws.ping();
            } catch {
              // Close handler cleans up unreachable sockets.
            }
          }
        }
      }
    }, HEARTBEAT_INTERVAL_MS);
    this.heartbeatTimer.unref?.();

    logger.info(`NOTIFICATION_HUB: Subscribed to Redis channel ${NOTIFICATION_REDIS_CHANNEL}`);
  }

  private handleRedisMessage(rawMessage: string): void {
    try {
      const payload = JSON.parse(rawMessage) as RealtimeNotificationPayload;
      if (!payload || !payload.receiver_id) return;

      const userSockets = this.socketsByUser.get(String(payload.receiver_id));
      if (!userSockets || userSockets.size === 0) return;

      const envelope = JSON.stringify({
        type: payload.type || "notification.created",
        data: payload,
      });

      for (const ws of userSockets) {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(envelope);
        }
      }
    } catch (error) {
      logger.error("NOTIFICATION_HUB: Failed to process Redis notification payload:", error);
    }
  }

  public registerClient(userId: string, ws: WebSocket): void {
    let userSockets = this.socketsByUser.get(userId);
    if (!userSockets) {
      userSockets = new Set<WebSocket>();
      this.socketsByUser.set(userId, userSockets);
    }

    if (userSockets.size >= MAX_SOCKETS_PER_USER) {
      const oldest = userSockets.values().next().value;
      if (oldest) {
        userSockets.delete(oldest);
        try {
          oldest.close(4000, "Superseded by newer connection");
        } catch {
          // Ignore close errors on stale sockets.
        }
      }
    }

    userSockets.add(ws);

    const removeSocket = () => {
      const setForUser = this.socketsByUser.get(userId);
      if (!setForUser) return;
      setForUser.delete(ws);
      if (setForUser.size === 0) {
        this.socketsByUser.delete(userId);
      }
    };

    ws.on("close", removeSocket);
    ws.on("error", removeSocket);
    ws.on("message", (raw) => {
      try {
        const msg = JSON.parse(raw.toString()) as { type?: string };
        if (msg?.type === "ping" && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "pong" }));
        }
      } catch {
        // Ignore malformed client frames.
      }
    });

    if (ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "connected", user_id: userId }));
    }
  }

  public async close(): Promise<void> {
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = null;
    }
    for (const userSockets of this.socketsByUser.values()) {
      for (const ws of userSockets) {
        try {
          ws.close(1001, "Server shutting down");
        } catch {
          // Ignore shutdown errors.
        }
      }
    }
    this.socketsByUser.clear();

    if (this.subscriber) {
      try {
        await this.subscriber.quit();
      } catch {
        this.subscriber.disconnect();
      }
      this.subscriber = null;
    }
    this.initialized = false;
  }
}
