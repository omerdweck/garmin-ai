import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In development the page runs on Vite (localhost:5173) and /api is
// forwarded to a local webapp process, so the browser sees one origin -
// exactly like production, where Caddy does the same forwarding.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: { "/api": process.env.API_URL ?? "http://localhost:8001" },
  },
  build: {
    outDir: "dist",
    // Phones on mobile data: no source maps shipped, small chunks.
    sourcemap: false,
    // The charts chunk (ECharts) is ~210 KB gzipped and loads only with the
    // first chart tab - expected, not a mistake worth a warning each build.
    chunkSizeWarningLimit: 700,
  },
});
