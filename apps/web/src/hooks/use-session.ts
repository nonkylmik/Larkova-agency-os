import { useQuery, useQueryClient } from "@tanstack/react-query";

import { authService } from "@/services/auth";
import type { SessionResponse } from "@/types/api";

export const sessionKey = ["auth", "session"] as const;

export function useSession() {
  return useQuery({
    queryKey: sessionKey,
    queryFn: ({ signal }) => authService.getSession(signal),
    staleTime: 60_000,
    retry: false,
  });
}

/** UI-only permission check. The API enforces every permission independently. */
export function can(session: SessionResponse | null | undefined, permission: string): boolean {
  return Boolean(session?.permissions.includes(permission));
}

export function useSetSession() {
  const queryClient = useQueryClient();
  return (session: SessionResponse | null) => {
    if (session === null) {
      queryClient.clear(); // drop every cached response of the previous user
    }
    queryClient.setQueryData(sessionKey, session);
  };
}
