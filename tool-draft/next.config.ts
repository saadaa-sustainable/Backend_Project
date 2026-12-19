import type { NextConfig } from "next";

// The backend API. Proxied, so the browser never makes a cross-origin call.
const API = process.env.TOOL_API ?? "http://localhost:8002";

const nextConfig: NextConfig = {
  // Tailwind v4 compiles through this loader (create-next-app's own wiring).
  turbopack: { rules: { "*.css": { loaders: ["@tailwindcss/turbopack"], as: "*.css" } } },
  async rewrites() { return [{ source: "/api/core/:path*", destination: `${API}/:path*` }]; },
};

export default nextConfig;
