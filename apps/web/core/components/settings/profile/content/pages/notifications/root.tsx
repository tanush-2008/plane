import { useEffect, useState } from "react";
import useSWR from "swr";
import { observer } from "mobx-react";
// plane imports
import { useTranslation } from "@plane/i18n";
import { Button } from "@plane/propel/button";
import { TOAST_TYPE, setToast } from "@plane/propel/toast";
// components
import { ProfileSettingsHeading } from "@/components/settings/profile/heading";
import { EmailSettingsLoader } from "@/components/ui/loader/settings/email";
// hooks
import { useWorkspaceNotifications } from "@/hooks/store/notifications";
// lib
import {
  disableBrowserPush,
  enableBrowserPush,
  getPushConfig,
  isFcmTokenActiveLocally,
  isPushSupported,
} from "@/lib/push-notifications";
// services
import { UserService } from "@/services/user.service";
// local imports
import { DiscordNotificationSettings } from "./discord-notification-settings";
import { NotificationsProfileSettingsForm } from "./email-notification-form";

const userService = new UserService();

const CONNECTION_LABELS = {
  connected: { label: "Live (WebSocket connected)", dot: "bg-green-500" },
  connecting: { label: "Connecting…", dot: "bg-amber-500" },
  disconnected: { label: "Offline", dot: "bg-neutral-400" },
};

export const NotificationsProfileSettings = observer(function NotificationsProfileSettings() {
  const { t } = useTranslation();
  const { realtimeConnectionState } = useWorkspaceNotifications();
  const [fcmEnabledServer, setFcmEnabledServer] = useState(false);
  const [pushSubscribed, setPushSubscribed] = useState(false);
  const [pushBusy, setPushBusy] = useState(false);

  // fetching user email notification settings
  const { data, isLoading } = useSWR("CURRENT_USER_EMAIL_NOTIFICATION_SETTINGS", () =>
    userService.currentUserEmailNotificationSettings()
  );

  useEffect(() => {
    setPushSubscribed(
      isFcmTokenActiveLocally() && typeof Notification !== "undefined" && Notification.permission === "granted"
    );
    getPushConfig().then((cfg) => {
      if (cfg) setFcmEnabledServer(Boolean(cfg.fcm_enabled));
    });
  }, []);

  const handleTogglePush = async () => {
    setPushBusy(true);
    try {
      if (pushSubscribed) {
        await disableBrowserPush();
        setPushSubscribed(false);
        setToast({
          type: TOAST_TYPE.SUCCESS,
          title: "Desktop push notifications disabled",
        });
      } else {
        const res = await enableBrowserPush();
        if (res.ok) {
          setPushSubscribed(true);
          setToast({
            type: TOAST_TYPE.SUCCESS,
            title: "Desktop push notifications enabled",
            message: "You will receive live background alerts from Firebase Cloud Messaging.",
          });
        } else {
          setToast({
            type: TOAST_TYPE.INFO,
            title: "Push notifications",
            message: res.reason || "Could not enable push notifications.",
          });
        }
      }
    } finally {
      setPushBusy(false);
    }
  };

  if (!data || isLoading) {
    return <EmailSettingsLoader />;
  }

  const conn = CONNECTION_LABELS[realtimeConnectionState] || CONNECTION_LABELS.disconnected;

  return (
    <div className="size-full">
      <ProfileSettingsHeading
        title={t("account_settings.notifications.heading")}
        description={t("account_settings.notifications.description")}
      />

      <div className="mt-6 space-y-3 rounded-md border border-subtle bg-surface-1 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h4 className="text-body-sm-medium text-primary">Live &amp; Push Notifications</h4>
            <p className="mt-0.5 text-body-xs-regular text-tertiary">
              Instant in-app WebSocket updates plus Firebase Cloud Messaging (FCM) background browser push alerts.
            </p>
          </div>
          <span className="inline-flex items-center gap-2 rounded-full border border-subtle px-2.5 py-1 text-caption-sm-medium text-secondary">
            <span className={`size-2 rounded-full ${conn.dot}`} />
            {conn.label}
          </span>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-subtle pt-3">
          <div className="text-body-xs-regular text-tertiary">
            {!isPushSupported()
              ? "Desktop browser push is unsupported in this browser."
              : !fcmEnabledServer
                ? "In-app WebSocket live alerts are active. Firebase Cloud Messaging keys are not configured on the server yet."
                : pushSubscribed
                  ? "Firebase Cloud Messaging desktop push is active on this browser."
                  : "Enable desktop push notifications to receive alerts even when this tab is closed."}
          </div>
          {isPushSupported() && (
            <Button
              variant={pushSubscribed ? "secondary" : "primary"}
              size="sm"
              loading={pushBusy}
              disabled={!fcmEnabledServer && !pushSubscribed}
              onClick={handleTogglePush}
            >
              {pushSubscribed ? "Disable desktop push" : "Enable desktop push"}
            </Button>
          )}
        </div>
      </div>

      <div className="mt-7">
        <NotificationsProfileSettingsForm data={data} />
        <DiscordNotificationSettings />
      </div>
    </div>
  );
});
