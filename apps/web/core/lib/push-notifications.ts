// Copyright (c) 2023-present Plane Software, Inc. and contributors
// SPDX-License-Identifier: AGPL-3.0-only
// See the LICENSE file for details.

import type { TPushNotificationConfig, TRealtimeNotificationEvent } from "@/services/workspace-notification.service";
import workspaceNotificationService from "@/services/workspace-notification.service";

const FCM_TOKEN_STORAGE_KEY = "vj_fcm_token";
const FIREBASE_SDK_VERSION = "10.14.1";
const FCM_SW_SCOPE = "/firebase-cloud-messaging-push-scope";

type FirebaseMessagingModule = {
  getMessaging: (app: unknown) => unknown;
  getToken: (
    messaging: unknown,
    opts: { vapidKey: string; serviceWorkerRegistration: ServiceWorkerRegistration }
  ) => Promise<string | null>;
  onMessage: (messaging: unknown, callback: (payload: any) => void) => () => void;
  deleteToken: (messaging: unknown) => Promise<boolean>;
};

let cachedPushConfig: TPushNotificationConfig | null = null;
let cachedFirebaseApp: unknown = null;
let foregroundUnsubscribe: (() => void) | null = null;

async function loadFirebaseSdks(): Promise<{
  initializeApp: (config: Record<string, string>) => unknown;
  getApps: () => unknown[];
  messagingMod: FirebaseMessagingModule;
}> {
  const appUrl = `https://www.gstatic.com/firebasejs/${FIREBASE_SDK_VERSION}/firebase-app.js`;
  const msgUrl = `https://www.gstatic.com/firebasejs/${FIREBASE_SDK_VERSION}/firebase-messaging.js`;
  const [appMod, msgMod] = await Promise.all([import(/* @vite-ignore */ appUrl), import(/* @vite-ignore */ msgUrl)]);
  return {
    initializeApp: appMod.initializeApp,
    getApps: appMod.getApps,
    messagingMod: msgMod as FirebaseMessagingModule,
  };
}

export function isPushSupported(): boolean {
  return (
    typeof window !== "undefined" && "Notification" in window && "serviceWorker" in navigator && "PushManager" in window
  );
}

export async function getPushConfig(forceRefresh = false): Promise<TPushNotificationConfig | null> {
  if (cachedPushConfig && !forceRefresh) return cachedPushConfig;
  try {
    cachedPushConfig = await workspaceNotificationService.fetchPushConfig();
    return cachedPushConfig;
  } catch {
    return null;
  }
}

async function getMessagingInstance(config: TPushNotificationConfig) {
  if (!config.fcm_enabled || !config.firebase_config || !config.vapid_key) {
    return null;
  }
  const { initializeApp, getApps, messagingMod } = await loadFirebaseSdks();
  if (!cachedFirebaseApp) {
    const existing = getApps();
    cachedFirebaseApp = existing.length > 0 ? existing[0] : initializeApp(config.firebase_config);
  }
  const registration = await registerPushServiceWorker(config);
  const messaging = messagingMod.getMessaging(cachedFirebaseApp);
  return { messaging, messagingMod, registration };
}

async function waitForServiceWorkerActive(registration: ServiceWorkerRegistration): Promise<void> {
  if (registration.active) return;
  const worker = registration.installing || registration.waiting;
  if (!worker) return;
  await new Promise<void>((resolve) => {
    const onStateChange = () => {
      if (worker.state === "activated" || worker.state === "redundant") {
        worker.removeEventListener("statechange", onStateChange);
        resolve();
      }
    };
    worker.addEventListener("statechange", onStateChange);
  });
}

async function registerPushServiceWorker(config: TPushNotificationConfig): Promise<ServiceWorkerRegistration> {
  const encodedConfig = encodeURIComponent(JSON.stringify(config.firebase_config));
  const swUrl = `${config.service_worker_url}?config=${encodedConfig}`;
  const registration = await navigator.serviceWorker.register(swUrl, {
    scope: FCM_SW_SCOPE,
  });
  await waitForServiceWorkerActive(registration);
  registration.active?.postMessage({
    type: "FIREBASE_CONFIG",
    config: config.firebase_config,
  });
  return registration;
}

export function isFcmTokenActiveLocally(): boolean {
  if (typeof window === "undefined") return false;
  try {
    return Boolean(localStorage.getItem(FCM_TOKEN_STORAGE_KEY));
  } catch {
    return false;
  }
}

export async function syncExistingPushRegistration(
  onForegroundMessage?: (event: TRealtimeNotificationEvent) => void
): Promise<boolean> {
  if (!isPushSupported()) return false;
  const config = await getPushConfig();
  if (!config?.fcm_enabled || !config.firebase_config || !config.vapid_key) {
    return false;
  }
  if (Notification.permission !== "granted") {
    return false;
  }

  try {
    const ctx = await getMessagingInstance(config);
    if (!ctx) return false;
    const token = await ctx.messagingMod.getToken(ctx.messaging, {
      vapidKey: config.vapid_key,
      serviceWorkerRegistration: ctx.registration,
    });
    if (!token) return false;

    const prev = localStorage.getItem(FCM_TOKEN_STORAGE_KEY);
    if (prev !== token) {
      await workspaceNotificationService.registerPushToken(token, "web");
      localStorage.setItem(FCM_TOKEN_STORAGE_KEY, token);
    }

    if (onForegroundMessage && !foregroundUnsubscribe) {
      foregroundUnsubscribe = ctx.messagingMod.onMessage(ctx.messaging, (payload: any) => {
        const data = payload?.data || {};
        if (!data.notification_id) return;
        onForegroundMessage({
          type: "notification.created",
          id: data.notification_id,
          workspace_slug: data.workspace_slug || null,
          project_id: data.project_id || null,
          receiver_id: "",
          entity_identifier: data.issue_id || null,
          title: payload?.notification?.body || payload?.notification?.title || "New notification",
          url: data.url || "/",
        });
      });
    }
    return true;
  } catch {
    return false;
  }
}

export async function enableBrowserPush(): Promise<{ ok: boolean; reason?: string }> {
  if (!isPushSupported()) {
    return { ok: false, reason: "This browser does not support desktop push notifications." };
  }
  const config = await getPushConfig(true);
  if (!config?.fcm_enabled || !config.firebase_config || !config.vapid_key) {
    return {
      ok: false,
      reason: "Firebase push keys are not configured on the server yet. In-app WebSocket live alerts remain active.",
    };
  }

  const permission = await Notification.requestPermission();
  if (permission !== "granted") {
    return { ok: false, reason: "Browser notification permission was denied." };
  }

  const ctx = await getMessagingInstance(config);
  if (!ctx) {
    return { ok: false, reason: "Could not initialize Firebase messaging." };
  }
  const token = await ctx.messagingMod.getToken(ctx.messaging, {
    vapidKey: config.vapid_key,
    serviceWorkerRegistration: ctx.registration,
  });
  if (!token) {
    return { ok: false, reason: "Failed to obtain a Firebase push registration token." };
  }

  await workspaceNotificationService.registerPushToken(token, "web");
  localStorage.setItem(FCM_TOKEN_STORAGE_KEY, token);
  return { ok: true };
}

export async function disableBrowserPush(): Promise<void> {
  let token: string | null = null;
  try {
    token = localStorage.getItem(FCM_TOKEN_STORAGE_KEY);
    localStorage.removeItem(FCM_TOKEN_STORAGE_KEY);
  } catch {
    // Ignore storage access failures.
  }

  if (foregroundUnsubscribe) {
    foregroundUnsubscribe();
    foregroundUnsubscribe = null;
  }

  try {
    await workspaceNotificationService.unregisterPushToken(token || undefined);
  } catch {
    // Best-effort server cleanup.
  }

  try {
    const config = await getPushConfig();
    if (config?.fcm_enabled) {
      const ctx = await getMessagingInstance(config);
      await ctx?.messagingMod.deleteToken(ctx.messaging);
    }
  } catch {
    // Ignore Firebase SW cleanup errors.
  }
}
