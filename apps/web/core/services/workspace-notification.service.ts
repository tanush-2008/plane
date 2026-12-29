/* eslint-disable no-useless-catch */

import { API_BASE_URL } from "@plane/constants";
import type {
  TNotificationPaginatedInfo,
  TNotificationPaginatedInfoQueryParams,
  TNotification,
  TUnreadNotificationsCount,
} from "@plane/types";
// services
import { APIService } from "@/services/api.service";

export type TRealtimeNotificationEvent = {
  type?: string;
  id: string;
  workspace_id?: string | null;
  workspace_slug?: string | null;
  project_id?: string | null;
  receiver_id: string;
  triggered_by_id?: string | null;
  entity_identifier?: string | null;
  entity_name?: string;
  title?: string;
  sender?: string;
  is_mentioned?: boolean;
  issue?: {
    id?: string;
    name?: string;
    identifier?: string;
    sequence_id?: number;
    state_name?: string;
    state_group?: string;
  } | null;
  url?: string;
  created_at?: string;
};

export type TFirebaseWebConfig = {
  apiKey: string;
  authDomain: string;
  projectId: string;
  storageBucket: string;
  messagingSenderId: string;
  appId: string;
};

export type TPushNotificationConfig = {
  websocket_enabled: boolean;
  websocket_path: string;
  active_devices: number;
  fcm_enabled: boolean;
  firebase_config: TFirebaseWebConfig | null;
  vapid_key: string | null;
  service_worker_url: string;
};

export class WorkspaceNotificationService extends APIService {
  constructor() {
    super(API_BASE_URL);
  }

  async fetchUnreadNotificationsCount(workspaceSlug: string): Promise<TUnreadNotificationsCount | undefined> {
    try {
      const { data } = await this.get(`/api/workspaces/${workspaceSlug}/users/notifications/unread/`);
      return data || undefined;
    } catch (error) {
      throw error;
    }
  }

  async fetchNotifications(
    workspaceSlug: string,
    params: TNotificationPaginatedInfoQueryParams
  ): Promise<TNotificationPaginatedInfo | undefined> {
    try {
      const { data } = await this.get(`/api/workspaces/${workspaceSlug}/users/notifications`, {
        params,
      });
      return data || undefined;
    } catch (error) {
      throw error;
    }
  }

  async updateNotificationById(
    workspaceSlug: string,
    notificationId: string,
    payload: Partial<TNotification>
  ): Promise<TNotification | undefined> {
    try {
      const { data } = await this.patch(
        `/api/workspaces/${workspaceSlug}/users/notifications/${notificationId}/`,
        payload
      );
      return data || undefined;
    } catch (error) {
      throw error;
    }
  }

  async markNotificationAsRead(workspaceSlug: string, notificationId: string): Promise<TNotification | undefined> {
    try {
      const { data } = await this.post(`/api/workspaces/${workspaceSlug}/users/notifications/${notificationId}/read/`);
      return data || undefined;
    } catch (error) {
      throw error;
    }
  }

  async markNotificationAsUnread(workspaceSlug: string, notificationId: string): Promise<TNotification | undefined> {
    try {
      const { data } = await this.delete(
        `/api/workspaces/${workspaceSlug}/users/notifications/${notificationId}/read/`
      );
      return data || undefined;
    } catch (error) {
      throw error;
    }
  }

  async markNotificationAsArchived(workspaceSlug: string, notificationId: string): Promise<TNotification | undefined> {
    try {
      const { data } = await this.post(
        `/api/workspaces/${workspaceSlug}/users/notifications/${notificationId}/archive/`
      );
      return data || undefined;
    } catch (error) {
      throw error;
    }
  }

  async markNotificationAsUnArchived(
    workspaceSlug: string,
    notificationId: string
  ): Promise<TNotification | undefined> {
    try {
      const { data } = await this.delete(
        `/api/workspaces/${workspaceSlug}/users/notifications/${notificationId}/archive/`
      );
      return data || undefined;
    } catch (error) {
      throw error;
    }
  }

  async markAllNotificationsAsRead(
    workspaceSlug: string,
    payload: TNotificationPaginatedInfoQueryParams
  ): Promise<TNotification | undefined> {
    try {
      const { data } = await this.post(`/api/workspaces/${workspaceSlug}/users/notifications/mark-all-read/`, payload);
      return data || undefined;
    } catch (error) {
      throw error;
    }
  }

  async fetchPushConfig(): Promise<TPushNotificationConfig> {
    const { data } = await this.get("/api/vj-startups/notifications/push-config/");
    return data;
  }

  async registerPushToken(token: string, deviceType = "web"): Promise<void> {
    await this.post("/api/vj-startups/notifications/push-tokens/", {
      token,
      device_type: deviceType,
    });
  }

  async unregisterPushToken(token?: string): Promise<void> {
    await this.delete("/api/vj-startups/notifications/push-tokens/", token ? { token } : undefined);
  }
}

const workspaceNotificationService = new WorkspaceNotificationService();

export default workspaceNotificationService;
