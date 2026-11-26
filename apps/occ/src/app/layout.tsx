import type { Metadata, Viewport } from "next";
import { Providers } from "./providers";
import { ServiceWorker } from "./sw-register";
import "@/styles/globals.css";

export const metadata: Metadata = {
  title: { default: "AeroNexus", template: "%s · AeroNexus" },
  description: "Cancellation prioritisation for flight disruptions: simulate the day, rank the options, explain the choice.",
  applicationName: "AeroNexus",
  manifest: "/manifest.webmanifest",
  appleWebApp: { capable: true, statusBarStyle: "black-translucent", title: "AeroNexus" },
  icons: {
    icon: [
      { url: "/icons/icon.svg", type: "image/svg+xml" },
      { url: "/icons/icon-192.png", sizes: "192x192", type: "image/png" },
      { url: "/icons/icon-512.png", sizes: "512x512", type: "image/png" },
    ],
    apple: "/icons/apple-touch-icon.png", // iOS ignores SVG here and needs an opaque PNG
  },
};

export const viewport: Viewport = {
  themeColor: "#141518",
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        {/* parks Chrome's one-time install prompt so the Pages sheet can offer "Install app" later */}
        <script dangerouslySetInnerHTML={{ __html: "addEventListener('beforeinstallprompt',function(e){e.preventDefault();window.__axInstall=e;dispatchEvent(new Event('ax:installable'))})" }} />
      </head>
      <body>
        <Providers>{children}</Providers>
        <ServiceWorker />
      </body>
    </html>
  );
}
