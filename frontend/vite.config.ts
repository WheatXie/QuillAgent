import { createRequire } from "node:module";
import { dirname } from "node:path";
import { fileURLToPath, URL } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// 沿阅读引擎的依赖树取配套的 WASM，避免运行期依赖外部 CDN。
const pdfEngine = createRequire(
  createRequire(import.meta.url).resolve("@embedpdf/engines/pdfium-worker-engine"),
);

// 开发期把 /api 转到本地后端，前端代码里就不必写死 http://localhost:8000
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "quill-pdfium": dirname(pdfEngine.resolve("@embedpdf/pdfium/pdfium.wasm")),
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8000",
    },
  },
});
