// Copyright (c) 2023-present Plane Software, Inc. and contributors
// SPDX-License-Identifier: AGPL-3.0-only
// See the LICENSE file for details.

import { EventEmitter } from "events";
import { afterEach, describe, expect, it, vi } from "vitest";
import WebSocket from "ws";

vi.mock("@plane/logger", () => ({
  logger: {
    info: vi.fn(),
    warn: vi.fn(),
    error: vi.fn(),
  },
}));

vi.mock("@/redis", () => ({
  redisManager: {
    getClient: vi.fn(),
  },
}));

import { redisManager } from "@/redis";
import { NotificationHub } from "@/services/notification-hub";

class FakeWebSocket extends EventEmitter {
  public readyState: number = WebSocket.OPEN;
  public sent: string[] = [];
  public closed = false;

  send = vi.fn((payload: string) => {
    this.sent.push(payload);
  });

  ping = vi.fn();

  close = vi.fn(() => {
    this.closed = true;
    this.readyState = WebSocket.CLOSED;
    this.emit("close");
  });
}

class FakeRedisSub extends EventEmitter {
  subscribe = vi.fn().mockResolvedValue(1);
  quit = vi.fn().mockResolvedValue("OK");
  disconnect = vi.fn();
}

describe("NotificationHub", () => {
  afterEach(async () => {
    await NotificationHub.getInstance().close();
    vi.restoreAllMocks();
  });

  it("routes Redis notification events exclusively to sockets owned by the receiver", async () => {
    const fakeSub = new FakeRedisSub();
    vi.mocked(redisManager.getClient).mockReturnValue({ duplicate: () => fakeSub } as any);

    const hub = NotificationHub.getInstance();
    await hub.initialize();
    expect(fakeSub.subscribe).toHaveBeenCalledWith("plane:notifications:live");

    const wsUserA = new FakeWebSocket();
    const wsUserB = new FakeWebSocket();
    hub.registerClient("user-a", wsUserA as unknown as WebSocket);
    hub.registerClient("user-b", wsUserB as unknown as WebSocket);

    expect(JSON.parse(wsUserA.sent[0])).toEqual({ type: "connected", user_id: "user-a" });

    fakeSub.emit(
      "message",
      "plane:notifications:live",
      JSON.stringify({
        type: "notification.created",
        id: "notif-1",
        receiver_id: "user-a",
        title: "Assigned to you",
      })
    );

    expect(wsUserA.sent).toHaveLength(2);
    expect(JSON.parse(wsUserA.sent[1])).toMatchObject({
      type: "notification.created",
      data: { id: "notif-1", receiver_id: "user-a", title: "Assigned to you" },
    });
    expect(wsUserB.sent).toHaveLength(1);
  });

  it("answers client ping frames with pong and cleans up closed sockets", async () => {
    const fakeSub = new FakeRedisSub();
    vi.mocked(redisManager.getClient).mockReturnValue({ duplicate: () => fakeSub } as any);

    const hub = NotificationHub.getInstance();
    await hub.initialize();

    const ws = new FakeWebSocket();
    hub.registerClient("user-ping", ws as unknown as WebSocket);
    ws.emit("message", Buffer.from(JSON.stringify({ type: "ping" })));

    expect(JSON.parse(ws.sent[1])).toEqual({ type: "pong" });

    ws.close();
    fakeSub.emit("message", "plane:notifications:live", JSON.stringify({ id: "notif-2", receiver_id: "user-ping" }));
    expect(ws.sent).toHaveLength(2);
  });
});
