import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The dev server runs on 127.0.0.1:5173 and sends /api to the FastAPI server.
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
  build: {
    outDir: "dist",
    chunkSizeWarningLimit: 1200,
  },
});
