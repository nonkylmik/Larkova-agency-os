/**
 * One-time setup token handling (ADR-004, owner requirement).
 *
 * The token arrives in the URL fragment (`/setup#token=…`). It is read once, removed from
 * the address bar and browser history immediately with `history.replaceState`, and then
 * kept in memory only: never in localStorage, sessionStorage, cookies or the URL.
 */

let captured: string | null | undefined;

const TOKEN_PATTERN = /^[A-Za-z0-9_-]{20,128}$/;

/** Read and strip the token. Idempotent: React StrictMode may call this twice. */
export function takeSetupTokenFromLocation(): string | null {
  if (captured !== undefined) return captured;
  const params = new URLSearchParams(window.location.hash.replace(/^#/, ""));
  const token = params.get("token");
  if (window.location.hash) {
    window.history.replaceState(window.history.state, "", window.location.pathname);
  }
  captured = token && TOKEN_PATTERN.test(token) ? token : null;
  return captured;
}

/** Forget the token once it has been submitted (successfully or not). */
export function discardSetupToken(): void {
  captured = null;
}

/** Test hook: reset module state between tests. */
export function resetSetupTokenForTests(): void {
  captured = undefined;
}
