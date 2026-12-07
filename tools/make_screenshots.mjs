import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const EDGE = "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe";
const PORT = 9370;
const BASE = "http://127.0.0.1:8799";
const ROOT = process.cwd();
const OUT = path.join(ROOT, "docs", "screenshots");
fs.mkdirSync(OUT, { recursive: true });
const profile = fs.mkdtempSync(path.join(os.tmpdir(), "y2obi-docs-"));
const sandbox = path.join(os.tmpdir(), "y2obi_devserver", "home");
fs.mkdirSync(sandbox, { recursive: true });
fs.writeFileSync(path.join(sandbox, "config.json"),
  JSON.stringify({ onboarded: true }, null, 2));

const media = path.join(sandbox, "A2O LITE - NEON.mp4");
const txt = path.join(sandbox, "A2O LITE - NEON.txt");
fs.writeFileSync(media, "x");
fs.writeFileSync(txt, "x");
fs.writeFileSync(path.join(sandbox, "history.json"), JSON.stringify([
  { id: "shot-1", title: "A2O LITE 'NEON' Official Video", path: media,
    transcript_path: txt, format: "mp4", quality: "1080p", kind: "youtube",
    status: "done", at: Date.now() / 1000, filename: path.basename(media) },
  { id: "shot-2", title: "Me at the zoo", path: media, format: "mp3",
    quality: "Best", kind: "youtube", status: "done",
    at: Date.now() / 1000 - 86400 },
  { id: "shot-3", title: "Designing for the web - episode 42", path: txt,
    format: "txt", kind: "transcript", status: "done",
    at: Date.now() / 1000 - 90000 },
], null, 2));

const edge = spawn(EDGE, ["--headless=new", "--disable-gpu", "--no-first-run",
  `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`, "about:blank"],
  { stdio: "ignore" });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
for (let i = 0; i < 100; i++) {
  try { if ((await fetch(`http://127.0.0.1:${PORT}/json/version`)).ok) break; } catch {}
  await sleep(250);
}
const list = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
const ws = new WebSocket(list.find((t) => t.type === "page").webSocketDebuggerUrl);
await new Promise((r) => { ws.onopen = r; });
let nextId = 0;
const pending = new Map();
ws.onmessage = (e) => {
  const m = JSON.parse(e.data);
  if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); return; }
  if (m.method === "Runtime.exceptionThrown") {
    console.log("EXC", m.params.exceptionDetails.exception?.description);
  }
};
const send = (method, params = {}) => {
  const id = ++nextId;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((r) => pending.set(id, r));
};
const ev = async (expression) => {
  const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  if (r.result?.exceptionDetails) throw new Error(r.result.exceptionDetails.exception?.description);
  return r.result?.result?.value;
};
const metrics = (w, h) => send("Emulation.setDeviceMetricsOverride",
  { width: w, height: h, deviceScaleFactor: 2, mobile: false });
const nav = async (url, wait = 1800) => { await send("Page.navigate", { url }); await sleep(wait); };
// Vitra persists its own theme in localStorage and can re-apply it after the
// devserver rewrote data-theme. Pin the attribute right before the shot so a
// light page never leaks into a dark one (that happened to the history shot).
const pinTheme = async (mode, accent = "green") => {
  await ev(`(() => {
    try { localStorage.setItem('vitra-theme', ${JSON.stringify(mode)}); } catch (e) {}
    document.documentElement.dataset.theme = ${JSON.stringify(mode)};
    document.documentElement.dataset.accent = ${JSON.stringify(accent)};
    return true;
  })()`);
  await sleep(250);
};
const shot = async (name, clip = null) => {
  const params = { format: "png", captureBeyondViewport: !!clip };
  if (clip) params.clip = Object.assign({ scale: 1 }, clip);
  const r = await send("Page.captureScreenshot", params);
  fs.writeFileSync(path.join(OUT, name + ".png"), Buffer.from(r.result.data, "base64"));
  console.log("shot", name);
};

await send("Page.enable");
await send("Runtime.enable");
await metrics(940, 900);

// Dark hero: the live downloading state.
await nav(`${BASE}/shot/dark/downloading`);
await pinTheme("dark");
await shot("hero-dark");

// The same state on a bright sheet.
await nav(`${BASE}/shot/light/downloading`);
await pinTheme("light");
await shot("light-downloading");

// Queue: one running, one queued, with the transcript option visible.
await nav(`${BASE}/shot/dark/full`);
await ev(`(() => { const b = document.getElementById('alsoTxt');
  if (!b.checked) b.click(); return true; })()`);
await ev(`(() => {
  const real = window.fetch.bind(window);
  window.fetch = (input, init) => {
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    if (url.includes('/api/download') && init && init.method === 'POST') {
      if (!window.__shotTask) window.__shotTask = 'shot' + Date.now();
      return Promise.resolve(new Response(JSON.stringify({task_id: window.__shotTask}),
        {status: 200, headers: {'Content-Type': 'application/json'}}));
    }
    if (url.includes('/api/progress/')) {
      return Promise.resolve(new Response(JSON.stringify({percent: 37,
        status: 'Downloading video...', done: false}),
        {status: 200, headers: {'Content-Type': 'application/json'}}));
    }
    return real(input, init);
  };
  return true;
})()`);
await ev(`document.getElementById('queueBtn').click()`);
await sleep(350);
await ev(`(() => { const t = document.getElementById('queueText');
  t.value = 'https://youtu.be/D968qfUZMUE\\nhttps://youtu.be/jNQXAC9IVRw';
  t.dispatchEvent(new Event('input'));
  document.querySelector('[data-qa="addstart"]').click(); return true; })()`);
await sleep(1200);
// Keep a link in the box so Add / Add and start are enabled in the shot.
await ev(`(() => { const t = document.getElementById('queueText');
  t.value = 'https://youtu.be/dQw4w9WgXcQ';
  t.dispatchEvent(new Event('input')); return true; })()`);
await pinTheme("dark");
await shot("queue");

// History, with real-looking entries.
await nav(`${BASE}/shot/dark/empty`);
await ev(`document.getElementById('historyLink').click()`);
await sleep(700);
await pinTheme("dark");
await shot("history");

// Settings, light theme.
await nav(`${BASE}/shot/light/settings`);
await pinTheme("light");
await shot("settings-light");

// The transcribing state, whole window. The two-column layout keeps the blue
// rail and the options visible at once, so a crop of the bar is no longer the
// best picture of what the app does while whisper runs.
await nav(`${BASE}/shot/dark/transcribing`);
await pinTheme("dark");
await sleep(500);
await shot("transcribing-dark");

// First run.
fs.writeFileSync(path.join(sandbox, "config.json"), "{}");
await nav(`${BASE}/shot/dark/empty`);
await pinTheme("dark");
await shot("onboarding");
fs.writeFileSync(path.join(sandbox, "config.json"),
  JSON.stringify({ onboarded: true }, null, 2));

ws.close();
spawnSync("taskkill", ["/PID", String(edge.pid), "/T", "/F"], { stdio: "ignore" });
try { fs.rmSync(profile, { recursive: true, force: true }); } catch {}
try { fs.unlinkSync(path.join(sandbox, "history.json")); } catch {}
try { fs.unlinkSync(media); } catch {}
try { fs.unlinkSync(txt); } catch {}
