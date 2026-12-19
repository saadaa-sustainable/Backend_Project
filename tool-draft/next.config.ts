import type { NextConfig } from "next";

// The backend API. Proxied, so the browser never makes a cross-origin call.
const API = process.env.TOOL_API ?? "http://localhost:8002";

const nextConfig: NextConfig = {
  // Tailwind v4 compiles through this loader (create-next-app's own wiring).
  turbopack: { rules: { "*.css": { loaders: ["@tailwindcss/turbopack"], as: "*.css" } } },
  // The copied pages read their API base from here: the proxy below, so the
  // API needs no CORS entry for this app. The assistant's server routes
  // cannot use a relative URL, so they get the real one.
  env: {
    NEXT_PUBLIC_API_BASE_URL: process.env.NEXT_PUBLIC_API_BASE_URL ?? "/api/core",
    ASSISTANT_BACKEND_URL: process.env.ASSISTANT_BACKEND_URL ?? API,
  },
  async rewrites() { return [{ source: "/api/core/:path*", destination: `${API}/:path*` }]; },
};

export default nextConfig;
