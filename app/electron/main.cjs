// Electron 메인: 창을 열고, 로컬 에이전트 서버에 붙는다. 서버가 없으면 띄운다.
// 앱은 DB · LLM 키를 갖지 않는다. 서버 토큰(secrets/server_token)만 읽어 화면에 넘긴다 (2번 문서 7장).
const { app, BrowserWindow, ipcMain, shell } = require("electron");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..", "..");            // 레포 루트
const HOST = process.env.AGENT_SERVER_HOST || "127.0.0.1";
const PORT = Number(process.env.AGENT_SERVER_PORT || 8765);
const BASE = `http://${HOST}:${PORT}`;
let server = null;          // 앱이 띄운 서버 프로세스 (앱이 끝나면 같이 끈다)
let serverLog = [];

function configFile() {
  if (process.env.AGENT_CONFIG) return process.env.AGENT_CONFIG;
  return fs.existsSync(path.join(ROOT, "config.yaml")) ? "config.yaml" : "config.demo.yaml";
}

function python() {
  const win = path.join(ROOT, ".venv", "Scripts", "python.exe");
  const nix = path.join(ROOT, ".venv", "bin", "python");
  return fs.existsSync(win) ? win : fs.existsSync(nix) ? nix : "python";
}

async function healthy() {
  try {
    const r = await fetch(`${BASE}/health`, { signal: AbortSignal.timeout(1500) });
    return r.ok;
  } catch {
    return false;
  }
}

function token() {
  if (process.env.AGENT_SERVER_TOKEN) return process.env.AGENT_SERVER_TOKEN;
  const p = path.join(ROOT, "secrets", "server_token");
  return fs.existsSync(p) ? fs.readFileSync(p, "utf-8").trim() : "";
}

async function ensureServer() {
  if (await healthy()) return { started: false };
  const cfg = configFile();
  server = spawn(python(), ["-m", "server.cli", "serve", "--config", cfg], { cwd: ROOT, windowsHide: true,
    env: { ...process.env, PYTHONIOENCODING: "utf-8" } });
  const keep = (b) => { serverLog.push(...b.toString().split(/\r?\n/).filter(Boolean)); serverLog = serverLog.slice(-200); };
  server.stdout.on("data", keep);
  server.stderr.on("data", keep);
  server.on("exit", (code) => { keep(Buffer.from(`[서버 종료 code=${code}]`)); server = null; });
  for (let i = 0; i < 90; i++) {                     // 브라우저 · DB 준비에 시간이 걸린다 (최대 약 45초)
    await new Promise((r) => setTimeout(r, 500));
    if (await healthy()) return { started: true, config: cfg };
    if (!server) break;
  }
  return { started: false, error: "서버를 띄우지 못했어요", config: cfg };
}

function createWindow() {
  const win = new BrowserWindow({
    width: 1280, height: 820, minWidth: 980, minHeight: 640, title: "취업 비서",
    backgroundColor: "#f6f5f2",
    webPreferences: { preload: path.join(__dirname, "preload.cjs"), contextIsolation: true, sandbox: true },
  });
  win.setMenuBarVisibility(false);
  win.webContents.setWindowOpenHandler(({ url }) => { shell.openExternal(url); return { action: "deny" }; });
  if (process.env.APP_DEV_URL) win.loadURL(process.env.APP_DEV_URL);
  else win.loadFile(path.join(__dirname, "..", "dist", "index.html"));
}

ipcMain.handle("agent:connect", async () => {
  const s = await ensureServer();
  return { base: BASE, token: token(), ...s };
});
ipcMain.handle("agent:serverLog", () => serverLog.slice(-60));
ipcMain.handle("agent:openExternal", (_e, url) => {
  if (/^https?:\/\//.test(url)) shell.openExternal(url);
});

app.whenReady().then(createWindow);
app.on("window-all-closed", () => {
  if (server) server.kill();
  app.quit();
});
