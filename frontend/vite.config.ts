import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": "http://localhost:8002",
      "/health": "http://localhost:8002",
      "/ready": "http://localhost:8002",
      "/docs": "http://localhost:8002",
      "/openapi.json": "http://localhost:8002",
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: "./src/test/setup.ts",
  },
});
