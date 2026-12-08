import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// `npm run dev` proxies the API to a local `buildroom serve --port 8080`.
export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: { "/api": { target: "http://localhost:8080", changeOrigin: true } } },
  build: { outDir: "dist", emptyOutDir: true },
});
