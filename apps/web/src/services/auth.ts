import { ApiError, api, call, setCsrfToken } from "@/services/api-client";
import type { SessionResponse } from "@/types/api";

function remember(session: SessionResponse): SessionResponse {
  setCsrfToken(session.csrf_token);
  return session;
}

export const authService = {
  /** Current session, or null when signed out. */
  async getSession(signal?: AbortSignal): Promise<SessionResponse | null> {
    try {
      return remember(await call(api.GET("/api/v1/auth/session", { signal })));
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        setCsrfToken(null);
        return null;
      }
      throw error;
    }
  },

  async login(email: string, password: string): Promise<SessionResponse> {
    return remember(await call(api.POST("/api/v1/auth/login", { body: { email, password } })));
  },

  /** Exchange a one-time setup token. The token is sent ONLY in this request body. */
  async completeSetup(token: string, password: string, displayName?: string): Promise<SessionResponse> {
    return remember(
      await call(
        api.POST("/api/v1/auth/setup", {
          body: { token, password, display_name: displayName || null },
        }),
      ),
    );
  },

  async changePassword(currentPassword: string, newPassword: string): Promise<SessionResponse> {
    return remember(
      await call(
        api.POST("/api/v1/auth/password", {
          body: { current_password: currentPassword, new_password: newPassword },
        }),
      ),
    );
  },

  async logout(): Promise<void> {
    try {
      await call(api.POST("/api/v1/auth/logout"));
    } finally {
      setCsrfToken(null);
    }
  },
};
