// 화면에 넘기는 것은 서버 주소 · 토큰과 링크 열기뿐이다
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("agent", {
  connect: () => ipcRenderer.invoke("agent:connect"),
  serverLog: () => ipcRenderer.invoke("agent:serverLog"),
  openExternal: (url) => ipcRenderer.invoke("agent:openExternal", url),
});
