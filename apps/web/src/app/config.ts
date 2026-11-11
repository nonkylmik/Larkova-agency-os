/**
 * Runtime configuration derived from Vite environment variables.
 * Only VITE_* variables reach the browser; never place secrets in them.
 */
const apiBaseUrl = (import.meta.env.VITE_API_BASE_URL || "/api/v1").replace(/\/+$/, "");

export const config = {
  apiBaseUrl,
  /** Origin the typed client targets; generated paths already include /api/v1. */
  apiOrigin: new URL(apiBaseUrl, window.location.origin).origin,
} as const;
