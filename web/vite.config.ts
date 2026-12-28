import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { PRODUCT_ID } from "./src/config";

// 各产品保持独立端口，避免多仓联调时将用户会话发送到错误的后端。
const ports: Record<string, number> = {
  agentsafety: 8611,
  conversations: 8612,
  evals: 8613,
  harness: 8614,
  gateway: 8615,
  advisor: 8616,
  studio: 8617,
  assets: 8618,
  clips: 8619,
  coach: 8620,
  tuning: 8621,
};
const target = process.env.ATLAS_API_TARGET ??
  `http://127.0.0.1:${ports[PRODUCT_ID.replace(/^atlas-/, "")] ?? 8611}`;
// 保留浏览器发送的 Host 和 Origin，保证开发代理也执行服务端同源校验。
const proxy = {
  "/api": { target, changeOrigin: false },
  "/health": { target, changeOrigin: false },
};

// 内存采样需要跨源隔离，开发和预览均只从当前站点加载 Worker 与 WASM。
const headers = {
  "Cross-Origin-Opener-Policy": "same-origin",
  "Cross-Origin-Embedder-Policy": "require-corp",
};

export default defineConfig({
  plugins: [react()],
  // 保留包内相对 Worker 路径，避免开发预打包后解析到依赖缓存目录。
  optimizeDeps: { exclude: ["@ffmpeg/ffmpeg", "@ffmpeg/core"] },
  server: { proxy, headers },
  preview: { proxy, headers },
  build: { outDir: "dist" },
});
