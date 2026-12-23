import type { NextConfig } from "next";

// Static export served by FastAPI (`flightlens serve`). cacheComponents / partialPrefetching are
// not supported with output: "export".
const nextConfig: NextConfig = {
  output: "export",
  trailingSlash: false,
  images: { unoptimized: true },
  turbopack: {
    rules: {
      "*.css": { loaders: ["@tailwindcss/turbopack"], as: "*.css" },
    },
  },
};

export default nextConfig;
