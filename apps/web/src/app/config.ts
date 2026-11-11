/**
 * Runtime configuration derived from Vite environment variables.
 * Only VITE_* variables reach the browser; never place secrets in them.
 */
export const config = {
  apiBaseUrl: (import.meta.env.VITE_API_BASE_URL || "/api/v1").replace(/\/+$/, ""),
} as const;
