import type { NextConfig } from "next";

// The browser only ever talks to this origin. /api/* is proxied to the FastAPI service, so session
// cookies stay same-origin and no wildcard CORS is needed.
const apiInternal = process.env.API_INTERNAL_URL ?? "http://localhost:8000";

const config: NextConfig = {
  poweredByHeader: false,
  experimental: {
    // Uploads stream through the /api proxy to the API (local storage). Default is 10 MB; keep this just
    // above MEDIA_MAX_VIDEO_BYTES (100 MiB). The API enforces the exact declared size per upload.
    proxyClientMaxBodySize: 101 * 1024 * 1024,
  },
  // The OAuth callback URL carries a one-time code and state, and media capability URLs carry a
  // signature: never write them to the dev server log.
  logging: {
    incomingRequests: {
      ignore: [/\/api\/instagram\/callback/, /\/api\/media\/uploads\/[^/]+\/content/, /\/api\/media\/delivery\//],
    },
  },
  // Also set by Caddy on a server; needed here where the host provides HTTPS itself (Railway).
  async headers() {
    if (process.env.NODE_ENV !== "production") return [];
    return [{ source: "/:path*", headers: [
      { key: "Strict-Transport-Security", value: "max-age=31536000" },
      { key: "X-Content-Type-Options", value: "nosniff" },
      { key: "X-Frame-Options", value: "DENY" },
      { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
    ] }];
  },
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${apiInternal}/api/:path*` }];
  },
};

export default config;
