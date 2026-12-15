import fs from "node:fs";
import path from "node:path";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

// 개발 서버 전용: 인라인 스크립트(빠른 새로고침) 때문에 CSP 줄을 빼고, 브라우저로 볼 때 서버 토큰을 건넨다.
// 빌드 결과(Electron)에는 CSP가 남고, 토큰은 Electron 메인이 넘긴다
const dev: Plugin = {
  name: "agent-dev",
  apply: "serve",
  transformIndexHtml: (html) => html.replace(/<meta http-equiv="Content-Security-Policy"[\s\S]*?\/>/, ""),
  configureServer(server) {
    server.middlewares.use("/__agent_token", (_req, res) => {
      const p = path.resolve(__dirname, "..", "secrets", "server_token");
      res.end(fs.existsSync(p) ? fs.readFileSync(p, "utf-8").trim() : "");
    });
  },
};

// 화면은 file://로 열리므로 상대 경로로 빌드한다
export default defineConfig({ plugins: [react(), dev], base: "./", server: { port: 5173, strictPort: true, host: "localhost" } });
