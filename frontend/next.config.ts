import type { NextConfig } from "next"

const nextConfig: NextConfig = {
  reactStrictMode: true,
  // The dashboard's icon rail sits on the left edge, so keep the dev-only
  // indicator out of its way.
  devIndicators: { position: "bottom-right" },
  output: "standalone",
  typescript: { ignoreBuildErrors: false },
  transpilePackages: ["motion"],
}

export default nextConfig
