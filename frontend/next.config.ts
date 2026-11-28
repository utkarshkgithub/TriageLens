import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  /* config options here */
  cacheComponents: true,
  experimental: {
    optimizePackageImports: ["react-icons/lu", "react-icons/si"],
  },
  partialPrefetching: true,
  async headers() {
    return [
      {
        source:
          "/:path(api|dashboard|reviews|insights|analytics|security|settings|projects|workflow|connections|login)/:rest*",
        headers: [
          { key: "X-Robots-Tag", value: "noindex, nofollow" },
          { key: "Cache-Control", value: "private, no-store" },
        ],
      },
    ];
  },
};

export default nextConfig;
