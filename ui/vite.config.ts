import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// The backend serves the built files from src/mcpgw/ui_dist (ADR section 15).
const backend = process.env.MCPGW_BACKEND ?? "http://localhost:8095";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    outDir: "../src/mcpgw/ui_dist",
    emptyOutDir: true,
    chunkSizeWarningLimit: 900,
  },
  server: {
    port: 5173,
    proxy: {
      "/api": { target: backend, changeOrigin: false },
      "/mcp": { target: backend, changeOrigin: false },
    },
  },
  test: {
    include: ["src/**/*.test.{ts,tsx}"],
    setupFiles: ["src/test/setup.ts"],
  },
});
