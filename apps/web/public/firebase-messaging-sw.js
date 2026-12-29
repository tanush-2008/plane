/* global firebase, self */

let initialized = false;

function initFirebaseFromConfig(config) {
  if (initialized || !config || !config.apiKey || !config.projectId || !config.messagingSenderId || !config.appId) {
    return;
  }
  try {
    importScripts("https://www.gstatic.com/firebasejs/10.14.1/firebase-app-compat.js");
    importScripts("https://www.gstatic.com/firebasejs/10.14.1/firebase-messaging-compat.js");
    if (!firebase.apps || firebase.apps.length === 0) {
      firebase.initializeApp(config);
    }
    const messaging = firebase.messaging();
    messaging.onBackgroundMessage((payload) => {
      const title = payload?.notification?.title || payload?.data?.title || "VJ Startups Notification";
      const body = payload?.notification?.body || payload?.data?.body || "You have a new workspace update.";
      const url = payload?.fcmOptions?.link || payload?.data?.url || "/";
      const tag = payload?.data?.notification_id || undefined;
      return self.registration.showNotification(title, {
        body,
        icon: "/icons/icon-192x192.png",
        badge: "/icons/icon-192x192.png",
        tag,
        data: { url },
      });
    });
    initialized = true;
  } catch (err) {
    console.warn("[firebase-messaging-sw] Init skipped:", err);
  }
}

try {
  const params = new URL(self.location.href).searchParams;
  const rawConfig = params.get("config");
  if (rawConfig) {
    initFirebaseFromConfig(JSON.parse(rawConfig));
  }
} catch {
  // Config may also arrive via postMessage.
}

self.addEventListener("message", (event) => {
  if (event?.data?.type === "FIREBASE_CONFIG") {
    initFirebaseFromConfig(event.data.config);
  }
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const targetUrl = event.notification?.data?.url || "/";
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clientList) => {
      for (const client of clientList) {
        if ("focus" in client) {
          client.focus();
          if ("navigate" in client && targetUrl) {
            return client.navigate(targetUrl);
          }
          return client;
        }
      }
      if (self.clients.openWindow) {
        return self.clients.openWindow(targetUrl);
      }
      return undefined;
    })
  );
});
