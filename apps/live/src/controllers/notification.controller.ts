// Copyright (c) 2023-present Plane Software, Inc. and contributors
// SPDX-License-Identifier: AGPL-3.0-only
// See the LICENSE file for details.

import type { Request } from "express";
import type WebSocket from "ws";
import { Controller, WebSocket as WSDecorator } from "@plane/decorators";
import { logger } from "@plane/logger";
import { NotificationHub } from "@/services/notification-hub";
import { UserService } from "@/services/user.service";

@Controller("/notifications")
export class NotificationController {
  [key: string]: unknown;
  private readonly userService = new UserService();
  private readonly notificationHub = NotificationHub.getInstance();

  @WSDecorator("/")
  async handleConnection(ws: WebSocket, req: Request) {
    let closedEarly = false;
    const markClosed = () => {
      closedEarly = true;
    };
    ws.once("close", markClosed);
    ws.on("error", (error: Error) => {
      closedEarly = true;
      logger.error("NOTIFICATION_CONTROLLER: WebSocket error:", error);
    });

    const cookie = req.headers.cookie?.toString();
    if (!cookie) {
      ws.close(4401, "Authentication required");
      return;
    }

    try {
      const user = await this.userService.currentUser(cookie);
      ws.off("close", markClosed);
      if (closedEarly || ws.readyState !== ws.OPEN) {
        return;
      }
      if (!user?.id) {
        ws.close(4401, "Unauthorized");
        return;
      }
      this.notificationHub.registerClient(String(user.id), ws);
    } catch {
      ws.off("close", markClosed);
      if (ws.readyState === ws.OPEN) {
        ws.close(4401, "Unauthorized");
      }
    }
  }
}
