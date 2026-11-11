import { api, call } from "@/services/api-client";
import type { BrandProfileBody } from "@/types/api";

type ClientRole = "client_manager" | "client_editor" | "client_viewer";
const byId = (clientId: string) => ({ params: { path: { client_id: clientId } } });

export const clientsService = {
  list: (signal?: AbortSignal) => call(api.GET("/api/v1/clients", { signal })),

  create: (name: string) => call(api.POST("/api/v1/clients", { body: { name, slug: null } })),

  get: (clientId: string, signal?: AbortSignal) =>
    call(api.GET("/api/v1/clients/{client_id}", { ...byId(clientId), signal })),

  rename: (clientId: string, name: string) =>
    call(api.PATCH("/api/v1/clients/{client_id}", { ...byId(clientId), body: { name } })),

  getBrandProfile: (clientId: string, signal?: AbortSignal) =>
    call(api.GET("/api/v1/clients/{client_id}/brand-profile", { ...byId(clientId), signal })),

  saveBrandProfile: (clientId: string, body: BrandProfileBody) =>
    call(api.PUT("/api/v1/clients/{client_id}/brand-profile", { ...byId(clientId), body })),

  listAccess: (clientId: string, signal?: AbortSignal) =>
    call(api.GET("/api/v1/clients/{client_id}/access", { ...byId(clientId), signal })),

  grantAccess: (clientId: string, userId: string, role: ClientRole) =>
    call(
      api.PUT("/api/v1/clients/{client_id}/access/{user_id}", {
        params: { path: { client_id: clientId, user_id: userId } },
        body: { role },
      }),
    ),

  revokeAccess: (clientId: string, userId: string) =>
    call(
      api.DELETE("/api/v1/clients/{client_id}/access/{user_id}", {
        params: { path: { client_id: clientId, user_id: userId } },
      }),
    ),
};

export const membersService = {
  list: (signal?: AbortSignal) => call(api.GET("/api/v1/members", { signal })),

  create: (email: string, displayName: string, role: "owner" | "admin" | "member") =>
    call(api.POST("/api/v1/members", { body: { email, display_name: displayName, role } })),

  changeRole: (userId: string, role: "owner" | "admin" | "member") =>
    call(
      api.PATCH("/api/v1/members/{user_id}", { params: { path: { user_id: userId } }, body: { role } }),
    ),

  setEnabled: (userId: string, enabled: boolean) =>
    call(
      enabled
        ? api.POST("/api/v1/members/{user_id}/enable", { params: { path: { user_id: userId } } })
        : api.POST("/api/v1/members/{user_id}/disable", { params: { path: { user_id: userId } } }),
    ),

  reissueSetupLink: (userId: string) =>
    call(api.POST("/api/v1/members/{user_id}/setup-link", { params: { path: { user_id: userId } } })),
};

export const auditService = {
  recent: (limit: number, signal?: AbortSignal) =>
    call(api.GET("/api/v1/audit-logs", { params: { query: { limit } }, signal })),
};
