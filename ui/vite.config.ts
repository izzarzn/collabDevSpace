import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// `npm run dev` proxies the API and the UI previews to a local `buildroom serve --port 8080`.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: "http://localhost:8080", changeOrigin: true },
      "/preview": { target: "http://localhost:8080", changeOrigin: true },
    },
  },
  // pdfmake is lazy-loaded; pre-bundle it so the first "Download PDF" click doesn't reload the page in dev.
  optimizeDeps: { include: ["pdfmake/build/pdfmake"] },
  build: { outDir: "dist", emptyOutDir: true },
});
