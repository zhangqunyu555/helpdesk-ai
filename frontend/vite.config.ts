import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: Object.fromEntries(
      [
        "/api",
        "/auth",
        "/tickets",
        "/drafts",
        "/documents",
        "/jobs",
        "/ai",
        "/readyz",
        "/runtime",
        "/metrics",
      ].map((path) => [path, "http://127.0.0.1:8008"]),
    ),
  },
});
