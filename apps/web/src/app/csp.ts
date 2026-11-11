/**
 * Content-Security-Policy for production builds (ADR-004 setup-page requirement, applied
 * to the whole SPA): only same-origin scripts, styles, fonts and API calls. No third-party
 * scripts, analytics or external resources can load.
 *
 * The Vite dev server is excluded because hot reload injects inline scripts.
 * `frame-ancestors` cannot be set from a meta tag; it belongs in the production HTTP
 * headers (M7), alongside this same policy.
 */
export const CONTENT_SECURITY_POLICY = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self'",
  "img-src 'self' data:",
  "font-src 'self'",
  "connect-src 'self'",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'self'",
].join("; ");

export function securityMetaTags(): string {
  return [
    `<meta http-equiv="Content-Security-Policy" content="${CONTENT_SECURITY_POLICY}" />`,
    '<meta name="referrer" content="no-referrer" />',
  ].join("\n    ");
}

/** Vite plugin: inject the security meta tags into the production index.html only. */
export function securityHeadersPlugin() {
  return {
    name: "larkova-security-meta",
    apply: "build" as const,
    transformIndexHtml(html: string) {
      return html.replace("<head>", `<head>\n    ${securityMetaTags()}`);
    },
  };
}
