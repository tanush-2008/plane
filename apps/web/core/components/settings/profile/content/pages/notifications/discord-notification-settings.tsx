/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useState } from "react";
import { AlertTriangle, Check, Copy, Link2, RefreshCw, Send, Unlink } from "lucide-react";
import { observer } from "mobx-react";
import useSWR from "swr";
// plane imports
import { Button } from "@plane/propel/button";
import { TOAST_TYPE, setToast } from "@plane/propel/toast";
import type { IDiscordLinkCodeResponse, IDiscordNotificationSettings, TDiscordDeliveryMode } from "@plane/types";
import { ToggleSwitch } from "@plane/ui";
// components
import { SettingsControlItem } from "@/components/settings/control-item";
import { ProfileSettingsHeading } from "@/components/settings/profile/heading";
// services
import { UserService } from "@/services/user.service";

const userService = new UserService();
const DISCORD_SETTINGS_SWR_KEY = "CURRENT_USER_DISCORD_NOTIFICATION_SETTINGS";

type BooleanDiscordPreferenceKey =
  | "is_enabled"
  | "notify_issue_assigned"
  | "notify_issue_mention"
  | "notify_issue_comment"
  | "notify_issue_state_change"
  | "notify_issue_completed"
  | "notify_issue_property_change"
  | "notify_invites_and_onboarding"
  | "notify_reminders";

const DELIVERY_MODE_OPTIONS: { value: TDiscordDeliveryMode; label: string; description: string }[] = [
  {
    value: "wing_channel",
    label: "Wing channel (@mentions)",
    description: "Post updates in your Wing's Discord channel and ping you there.",
  },
  {
    value: "dm",
    label: "Direct messages",
    description: "Send notifications privately as Discord DMs from the bot.",
  },
  {
    value: "both",
    label: "Both wing channel & DM",
    description: "Ping you in your Wing channel and send a private DM copy.",
  },
];

function extractErrorMessage(error: unknown, fallback: string): string {
  if (error && typeof error === "object" && "error" in error && typeof error.error === "string") {
    return error.error;
  }
  return fallback;
}

export const DiscordNotificationSettings = observer(function DiscordNotificationSettings() {
  const [linkCode, setLinkCode] = useState<IDiscordLinkCodeResponse | null>(null);
  const [discordUsernameInput, setDiscordUsernameInput] = useState("");
  const [isGeneratingCode, setIsGeneratingCode] = useState(false);
  const [isLinkingUsername, setIsLinkingUsername] = useState(false);
  const [isSendingTest, setIsSendingTest] = useState(false);
  const [isUnlinking, setIsUnlinking] = useState(false);
  const [isCopied, setIsCopied] = useState(false);

  const { data, isLoading, mutate } = useSWR<IDiscordNotificationSettings>(
    DISCORD_SETTINGS_SWR_KEY,
    () => userService.getCurrentUserDiscordNotificationSettings(),
    {
      refreshInterval: (current) => (linkCode && !current?.is_linked ? 5000 : 0),
    }
  );

  useEffect(() => {
    if (data?.is_linked && linkCode) {
      setLinkCode(null);
      setToast({
        type: TOAST_TYPE.SUCCESS,
        title: "Discord connected",
        message: "Your Discord account is now linked for notifications.",
      });
    }
  }, [data?.is_linked, linkCode]);

  const handleGenerateCode = async () => {
    setIsGeneratingCode(true);
    try {
      const generated = await userService.generateDiscordLinkCode();
      setLinkCode(generated);
      setIsCopied(false);
    } catch (error: unknown) {
      setToast({
        type: TOAST_TYPE.ERROR,
        title: "Error",
        message: extractErrorMessage(error, "Failed to generate Discord link code."),
      });
    } finally {
      setIsGeneratingCode(false);
    }
  };

  const handleLinkByUsername = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = discordUsernameInput.trim();
    if (!cleaned) return;
    setIsLinkingUsername(true);
    try {
      const updated = await userService.linkDiscordByUsername(cleaned);
      setDiscordUsernameInput("");
      setLinkCode(null);
      await mutate(updated, false);
      setToast({
        type: TOAST_TYPE.SUCCESS,
        title: "Discord connected",
        message: `Linked to @${updated.discord_username || cleaned}.`,
      });
    } catch (error: unknown) {
      setToast({
        type: TOAST_TYPE.ERROR,
        title: "Lookup failed",
        message: extractErrorMessage(error, "Could not link by Discord username. Try the /link code instead."),
      });
    } finally {
      setIsLinkingUsername(false);
    }
  };

  const handleCopyCommand = async () => {
    if (!linkCode) return;
    try {
      await navigator.clipboard.writeText(linkCode.command);
      setIsCopied(true);
      setTimeout(() => setIsCopied(false), 2000);
    } catch (_error) {
      setToast({
        type: TOAST_TYPE.ERROR,
        title: "Copy failed",
        message: "Please copy the command manually.",
      });
    }
  };

  const handleSendTest = async () => {
    setIsSendingTest(true);
    try {
      const res = await userService.sendTestDiscordNotification();
      await mutate(res.discord, false);
      setToast({
        type: TOAST_TYPE.SUCCESS,
        title: "Test notification sent",
        message: res.message,
      });
    } catch (error: unknown) {
      await mutate();
      setToast({
        type: TOAST_TYPE.ERROR,
        title: "Delivery failed",
        message: extractErrorMessage(error, "Could not send test Discord notification."),
      });
    } finally {
      setIsSendingTest(false);
    }
  };

  const handleUnlink = async () => {
    setIsUnlinking(true);
    try {
      const updated = await userService.unlinkDiscordAccount();
      setLinkCode(null);
      await mutate(updated, false);
      setToast({
        type: TOAST_TYPE.SUCCESS,
        title: "Discord disconnected",
        message: "Your Discord account has been unlinked from Plane notifications.",
      });
    } catch (error: unknown) {
      setToast({
        type: TOAST_TYPE.ERROR,
        title: "Error",
        message: extractErrorMessage(error, "Failed to disconnect Discord account."),
      });
    } finally {
      setIsUnlinking(false);
    }
  };

  const handleTogglePreference = async (key: BooleanDiscordPreferenceKey, value: boolean) => {
    if (!data) return;
    const optimistic = { ...data, [key]: value };
    await mutate(optimistic, false);
    try {
      const saved = await userService.updateCurrentUserDiscordNotificationSettings({ [key]: value });
      await mutate(saved, false);
      setToast({
        type: TOAST_TYPE.SUCCESS,
        title: "Success",
        message: "Discord notification preference updated.",
      });
    } catch (error: unknown) {
      await mutate(data, false);
      setToast({
        type: TOAST_TYPE.ERROR,
        title: "Error",
        message: extractErrorMessage(error, "Failed to update Discord notification preference."),
      });
    }
  };

  const handleDeliveryModeChange = async (delivery_mode: TDiscordDeliveryMode) => {
    if (!data || data.delivery_mode === delivery_mode) return;
    const optimistic = { ...data, delivery_mode };
    await mutate(optimistic, false);
    try {
      const saved = await userService.updateCurrentUserDiscordNotificationSettings({ delivery_mode });
      await mutate(saved, false);
      setToast({
        type: TOAST_TYPE.SUCCESS,
        title: "Delivery mode updated",
        message: "Discord notification delivery preference saved.",
      });
    } catch (error: unknown) {
      await mutate(data, false);
      setToast({
        type: TOAST_TYPE.ERROR,
        title: "Error",
        message: extractErrorMessage(error, "Failed to update delivery mode."),
      });
    }
  };

  if (isLoading || !data) {
    return (
      <div className="mt-8 border-t border-subtle-1 pt-7">
        <div className="h-24 animate-pulse rounded-lg bg-layer-2" />
      </div>
    );
  }

  return (
    <div className="mt-8 border-t border-subtle-1 pt-7">
      <ProfileSettingsHeading
        title="Discord notifications"
        description="Link your Discord account to be @mentioned in your Wing's Discord channel or receive direct messages."
      />

      <div className="mt-5 rounded-lg border border-subtle-1 bg-layer-2 p-4">
        {data.is_linked ? (
          <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
            <div className="flex flex-col gap-1">
              <div className="flex items-center gap-2">
                <span className="text-body-sm-medium text-primary">
                  Connected as {data.discord_username ? `@${data.discord_username}` : "Discord user"}
                </span>
                <span
                  className={`rounded-full px-2 py-0.5 text-caption-sm-medium ${
                    data.is_enabled ? "bg-success-subtle text-success-primary" : "bg-layer-3 text-tertiary"
                  }`}
                >
                  {data.is_enabled ? "Active" : "Paused"}
                </span>
              </div>
              <p className="text-caption-md-regular text-tertiary">
                Discord ID: <code className="text-secondary">{data.discord_user_id}</code>
                {data.wing_name ? (
                  <>
                    {" "}
                    • Wing: <span className="text-secondary">{data.wing_name}</span> (
                    {data.wing_channel_configured ? "channel configured" : "no channel configured yet"})
                  </>
                ) : null}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="secondary"
                size="lg"
                prependIcon={<Send />}
                loading={isSendingTest}
                onClick={handleSendTest}
              >
                {data.delivery_mode === "wing_channel" && data.wing_channel_configured
                  ? "Send test ping"
                  : "Send test DM"}
              </Button>
              <Button
                variant="error-outline"
                size="lg"
                prependIcon={<Unlink />}
                loading={isUnlinking}
                onClick={handleUnlink}
              >
                Disconnect
              </Button>
            </div>
          </div>
        ) : (
          <div className="flex flex-col gap-4">
            <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
              <div className="flex flex-col gap-1">
                <span className="text-body-sm-medium text-primary">No Discord account linked</span>
                <p className="text-caption-md-regular text-secondary">
                  Link by entering your Discord username (if you are in the server) or generate a{" "}
                  <code className="text-primary">/link &lt;code&gt;</code> command.
                </p>
              </div>
              <Button
                variant="primary"
                size="lg"
                prependIcon={<Link2 />}
                loading={isGeneratingCode}
                onClick={handleGenerateCode}
              >
                {linkCode ? "Generate new code" : "Generate /link code"}
              </Button>
            </div>

            <form onSubmit={handleLinkByUsername} className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                value={discordUsernameInput}
                onChange={(e) => setDiscordUsernameInput(e.target.value)}
                placeholder="Enter your Discord username (e.g. manojkumar)"
                className="focus:border-accent-primary min-w-60 flex-1 rounded-md border border-subtle-1 bg-surface-1 px-3 py-1.5 text-body-xs-regular text-primary outline-none"
              />
              <Button
                type="submit"
                variant="secondary"
                size="lg"
                loading={isLinkingUsername}
                disabled={!discordUsernameInput.trim()}
              >
                Link by username
              </Button>
            </form>

            {linkCode && (
              <div className="flex flex-col gap-2 rounded-md border border-subtle-1 bg-surface-1 p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-col gap-0.5">
                    <span className="text-caption-md-medium text-primary">Run this slash command in Discord:</span>
                    <code className="text-body-sm-medium text-accent-primary">{linkCode.command}</code>
                  </div>
                  <div className="flex items-center gap-2">
                    <Button
                      variant="secondary"
                      size="base"
                      prependIcon={isCopied ? <Check /> : <Copy />}
                      onClick={handleCopyCommand}
                    >
                      {isCopied ? "Copied" : "Copy command"}
                    </Button>
                    <Button variant="tertiary" size="base" prependIcon={<RefreshCw />} onClick={() => mutate()}>
                      Check status
                    </Button>
                  </div>
                </div>
                <p className="text-caption-sm-regular text-tertiary">
                  Code expires in {linkCode.ttl_minutes} minutes. Waiting for confirmation from Discord...
                </p>
              </div>
            )}
          </div>
        )}

        {data.last_error && (
          <div className="mt-3 flex items-start gap-2 rounded-md border border-danger-strong/40 bg-danger-subtle p-3 text-caption-md-regular text-danger-primary">
            <AlertTriangle className="mt-0.5 size-4 shrink-0" />
            <span>Last delivery issue: {data.last_error}</span>
          </div>
        )}

        {!data.bot_configured && (
          <p className="mt-3 text-caption-md-regular text-tertiary">
            Note: Discord bot delivery credentials are not yet configured on this server, so notifications cannot be
            sent until an administrator sets <code className="text-secondary">DISCORD_BOT_TOKEN</code> or{" "}
            <code className="text-secondary">DISCORD_BOT_INTERNAL_URL</code>.
          </p>
        )}
      </div>

      <div className="mt-4 flex flex-col gap-y-1">
        <SettingsControlItem
          title="Enable Discord notifications"
          description="Master switch for Discord channel @mentions and DM notifications."
          control={
            <ToggleSwitch
              value={data.is_enabled}
              onChange={(val: boolean) => handleTogglePreference("is_enabled", val)}
              size="sm"
            />
          }
        />

        <div className={!data.is_enabled ? "pointer-events-none opacity-50" : ""}>
          <div className="py-3">
            <h4 className="text-body-sm-medium text-primary">Delivery destination</h4>
            <p className="text-caption-md-regular text-secondary">
              Choose whether Discord alerts post in your Wing channel, via DM, or both.
            </p>
            <div className="mt-2.5 grid grid-cols-1 gap-2 md:grid-cols-3">
              {DELIVERY_MODE_OPTIONS.map((option) => {
                const isSelected = data.delivery_mode === option.value;
                return (
                  <button
                    key={option.value}
                    type="button"
                    onClick={() => handleDeliveryModeChange(option.value)}
                    className={`rounded-md border p-3 text-left transition-colors ${
                      isSelected
                        ? "border-accent-primary bg-accent-subtle/30"
                        : "border-subtle-1 bg-layer-2 hover:bg-layer-3"
                    }`}
                  >
                    <div className="text-body-xs-medium text-primary">{option.label}</div>
                    <div className="mt-0.5 text-caption-sm-regular text-tertiary">{option.description}</div>
                  </button>
                );
              })}
            </div>
          </div>

          <SettingsControlItem
            title="Assigned to me"
            description="Notify me on Discord when a work item is assigned to me."
            control={
              <ToggleSwitch
                value={data.notify_issue_assigned}
                onChange={(val: boolean) => handleTogglePreference("notify_issue_assigned", val)}
                size="sm"
              />
            }
          />
          <SettingsControlItem
            title="Mentions"
            description="Notify me on Discord when someone @mentions me in a work item or comment."
            control={
              <ToggleSwitch
                value={data.notify_issue_mention}
                onChange={(val: boolean) => handleTogglePreference("notify_issue_mention", val)}
                size="sm"
              />
            }
          />
          <SettingsControlItem
            title="Comments"
            description="Notify me on Discord when a new comment is posted on work items I follow."
            control={
              <ToggleSwitch
                value={data.notify_issue_comment}
                onChange={(val: boolean) => handleTogglePreference("notify_issue_comment", val)}
                size="sm"
              />
            }
          />
          <SettingsControlItem
            title="State changes"
            description="Notify me on Discord when a work item moves between workflow states."
            control={
              <ToggleSwitch
                value={data.notify_issue_state_change}
                onChange={(val: boolean) => handleTogglePreference("notify_issue_state_change", val)}
                size="sm"
              />
            }
          />
          <div className="border-l-3 border-subtle-1 pl-3">
            <SettingsControlItem
              title="Work item completed"
              description="Notify me on Discord when a work item I follow reaches a completed state."
              control={
                <ToggleSwitch
                  value={data.notify_issue_completed}
                  onChange={(val: boolean) => handleTogglePreference("notify_issue_completed", val)}
                  size="sm"
                />
              }
            />
          </div>
          <SettingsControlItem
            title="Property changes"
            description="Notify me on Discord when priorities, dates, labels, or other fields change."
            control={
              <ToggleSwitch
                value={data.notify_issue_property_change}
                onChange={(val: boolean) => handleTogglePreference("notify_issue_property_change", val)}
                size="sm"
              />
            }
          />
          <SettingsControlItem
            title="Invites & onboarding"
            description="Notify me on Discord about project, wing, or startup additions and approvals."
            control={
              <ToggleSwitch
                value={data.notify_invites_and_onboarding}
                onChange={(val: boolean) => handleTogglePreference("notify_invites_and_onboarding", val)}
                size="sm"
              />
            }
          />
          <SettingsControlItem
            title="Reminders"
            description="Notify me on Discord for scheduled or due-date task reminders."
            control={
              <ToggleSwitch
                value={data.notify_reminders}
                onChange={(val: boolean) => handleTogglePreference("notify_reminders", val)}
                size="sm"
              />
            }
          />
        </div>
      </div>
    </div>
  );
});
