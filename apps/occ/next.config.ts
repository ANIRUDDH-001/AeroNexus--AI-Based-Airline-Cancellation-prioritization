import type { NextConfig } from "next";

// Local development proxies /api -> the FastAPI engine so the browser never needs CORS.
// Production (Vercel) sets NEXT_PUBLIC_API_URL and calls the engine directly.
const API_TARGET = process.env.API_PROXY_TARGET || "http://127.0.0.1:8000";
const localOperations = process.env.AERONEXUS_LOCAL_OPERATIONS === "1";
const localApiPort = Number(process.env.AERONEXUS_LOCAL_API_PORT ?? "8000");
if (localOperations && (!Number.isSafeInteger(localApiPort) || localApiPort < 1024 || localApiPort > 65535)) {
  throw new Error("AERONEXUS_LOCAL_API_PORT must be an integer between 1024 and 65535.");
}
const legacyPages = ["/", "/flights", "/runs", "/parameters", "/cases", "/data", "/how-it-works"];

const nextConfig: NextConfig = {
  reactStrictMode: true,
  env: { NEXT_PUBLIC_LOCAL_OPERATIONS: localOperations ? "1" : "0" },
  devIndicators: false,
  async headers() {
    if (!localOperations) return [];
    const devEval = process.env.NODE_ENV === "development" ? " 'unsafe-eval'" : "";
    return [{
      source: "/operations/:path*",
      headers: [
        { key: "Cache-Control", value: "no-store" },
        { key: "Referrer-Policy", value: "no-referrer" },
        { key: "X-Content-Type-Options", value: "nosniff" },
        { key: "X-Frame-Options", value: "DENY" },
        { key: "Content-Security-Policy", value: [
          "default-src 'self'",
          `script-src 'self' 'unsafe-inline'${devEval}`,
          "style-src 'self' 'unsafe-inline'",
          "img-src 'self' data:",
          "connect-src 'self'",
          "object-src 'none'",
          "base-uri 'none'",
          "frame-ancestors 'none'",
          "form-action 'self'",
        ].join("; ") },
      ],
    }];
  },
  async redirects() {
    return localOperations ? legacyPages.map((source) => ({
      source, destination: "/operations", permanent: false,
    })) : [];
  },
  async rewrites() {
    if (localOperations) return [{
      source: "/api/v1/:path*",
      destination: `http://127.0.0.1:${localApiPort}/v1/:path*`,
    }];
    if (process.env.NEXT_PUBLIC_API_URL) return [];
    return [{ source: "/api/:path*", destination: `${API_TARGET}/:path*` }];
  },
};

export default nextConfig;
