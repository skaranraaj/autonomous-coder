import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      // REST API → Node proxy (which forwards to FastAPI)
      "/api": {
        target: "http://localhost:3001",
        changeOrigin: true,
      },
      // Screenshots served by Node
      "/screenshots": {
        target: "http://localhost:3001",
        changeOrigin: true,
      },
      // WebSocket → FastAPI DIRECTLY (bypass Node to avoid ECONNRESET)
      "/ws": {
        target: "ws://localhost:8000",
        ws: true,
        changeOrigin: true,
      },
    },
  },
});