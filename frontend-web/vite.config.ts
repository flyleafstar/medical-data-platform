import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      events: fileURLToPath(new URL("./src/shims/events.ts", import.meta.url)),
      url: fileURLToPath(new URL("./src/shims/url.ts", import.meta.url)),
    },
  },
  assetsInclude: ["**/*.wasm"],
  worker: {
    format: "es",
  },
  optimizeDeps: {
    exclude: ["@cornerstonejs/dicom-image-loader"],
    // DICOM loader 的 worker 需要保留原路径，CommonJS 解码器单独转为 ES 模块。
    include: [
      "dicom-parser",
      "@cornerstonejs/codec-charls/decodewasmjs",
      "@cornerstonejs/codec-libjxl/decodewasmjs",
      "@cornerstonejs/codec-libjpeg-turbo-8bit/decodewasmjs",
      "@cornerstonejs/codec-openjpeg/decodewasmjs",
      "@cornerstonejs/codec-openjph/wasmjs",
    ],
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": {
        target: process.env.PILOT_API_TARGET || "http://127.0.0.1:8087",
        // Keep the browser's same-origin Host for session and origin validation.
        changeOrigin: false,
      },
    },
  },
  build: {
    target: "es2020",
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("node_modules/@cornerstonejs") || id.includes("node_modules/@kitware")) {
            return "cornerstone";
          }
          if (id.includes("node_modules/zrender")) {
            return "zrender";
          }
          if (id.includes("node_modules/echarts")) {
            return "echarts";
          }
          if (
            id.includes("vite/preload-helper") ||
            id.includes("node_modules/react") ||
            id.includes("node_modules/react-dom") ||
            id.includes("node_modules/react-router")
          ) {
            return "react";
          }
          return undefined;
        },
      },
    },
  },
});
