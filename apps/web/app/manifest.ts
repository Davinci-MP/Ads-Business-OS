import type { MetadataRoute } from "next";

export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "VEX TECH — Ads Business OS",
    short_name: "VEX TECH",
    description: "Hộp thư khách hàng và điều hành Ads Business OS",
    start_url: "/inbox",
    scope: "/",
    display: "standalone",
    background_color: "#ffffff",
    theme_color: "#2563eb",
    icons: [
      { src: "/vextech-icon-192.png", sizes: "192x192", type: "image/png", purpose: "any" },
      { src: "/vextech-icon-512.png", sizes: "512x512", type: "image/png", purpose: "any" },
    ],
  };
}
