import type { NextConfig } from "next";

// The tracker API. Proxied, so the browser never makes a cross-origin call.
const API = process.env.TRACKER_API ?? "http://localhost:8002";

const nextConfig: NextConfig = {
  // Tailwind v4 compiles through this loader (create-next-app's own wiring).
  turbopack: { rules: { "*.css": { loaders: ["@tailwindcss/turbopack"], as: "*.css" } } },
  async rewrites() {
    return [{ source: "/api/tracker/:path*", destination: `${API}/admin/analytics/:path*` }];
  },
};

export default nextConfig;
