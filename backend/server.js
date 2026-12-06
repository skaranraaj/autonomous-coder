/**
 * server.js — Express proxy + dynamic app preview proxy.
 *
 * The key addition: /preview/* proxies to whatever port the generated app
 * is currently running on. This puts the preview on the SAME origin as the
 * UI (localhost:3001), so Chrome's cross-origin iframe restriction doesn't fire.
 *
 * The FastAPI backend tells us the current app port via:
 *   POST /api/preview-port { port: 5000 }
 */

require("dotenv").config();
const express  = require("express");
const cors     = require("cors");
const http     = require("http");
const WebSocket = require("ws");
const path     = require("path");

const app        = express();
const PORT       = process.env.PORT || 3001;
const PYTHON_API = process.env.PYTHON_API || "http://localhost:8000";
const PYTHON_HOST = "localhost";
const PYTHON_PORT = 8000;

// Track the current generated-app port per session
// { sessionId: port }
const appPorts = {};
let defaultAppPort = null;  // fallback

app.use(cors({ origin: "*" }));
app.use(express.json());

// ── Screenshots ───────────────────────────────────────────────────────────────
app.use(
  "/screenshots",
  express.static(path.resolve(__dirname, "..", "screenshots"))
);

// ── Register app port (called by FastAPI when app launches) ───────────────────
app.post("/register-app-port", (req, res) => {
  const { port, session_id } = req.body || {};
  if (port) {
    defaultAppPort = port;
    if (session_id) appPorts[session_id] = port;
    console.log(`[preview] Registered app port ${port} for session ${session_id || "default"}`);
  }
  res.json({ status: "ok", port });
});

app.get("/registered-port", (req, res) => {
  const { session_id } = req.query;
  const port = (session_id && appPorts[session_id]) || defaultAppPort;
  res.json({ port });
});

// ── Dynamic preview proxy — same-origin so iframe works ──────────────────────
app.use("/preview", (req, res) => {
  const sessionId = req.query._sid || req.headers["x-session-id"];
  const targetPort = (sessionId && appPorts[sessionId]) || defaultAppPort;

  if (!targetPort) {
    res.status(503).send(`
      <html><body style="background:#0a0d14;color:#4a5f84;font-family:monospace;
        display:flex;align-items:center;justify-content:center;height:100vh;margin:0">
        <div style="text-align:center">
          <div style="font-size:48px;opacity:0.2;margin-bottom:16px">🖥</div>
          <div style="font-size:14px;color:#7a9cc8">App not running yet</div>
          <div style="font-size:11px;margin-top:8px">Waiting for pipeline to launch the app...</div>
        </div>
      </body></html>
    `);
    return;
  }

  // Strip /preview prefix and any _sid query param
  const isVite = targetPort >= 5173 && targetPort <= 5200;

  let targetPath;
  if (isVite) {
    // Keep full path including /preview — Vite's base path expects it
    targetPath = req.originalUrl.split("?")[0];
  } else {
    // Flask: strip /preview prefix, serve from root
    targetPath = req.path || "/";
  }
  const qs = new URLSearchParams(req.query);
  qs.delete("_sid");
  const queryString = qs.toString();
  const fullPath = targetPath + (queryString ? "?" + queryString : "");

  const options = {
    hostname: "localhost",
    port: targetPort,
    path: fullPath,
    method: req.method,
    headers: {
      ...req.headers,
      host: `localhost:${targetPort}`,
    },
  };

  console.log(`[preview] Proxying ${req.method} ${fullPath} → localhost:${targetPort}`);

  const proxyReq = http.request(options, (proxyRes) => {
    // Rewrite redirect Location headers to go through /preview
    if (proxyRes.headers.location) {
      proxyRes.headers.location = "/preview" + proxyRes.headers.location;
    }

    // Rewrite Content-Security-Policy to allow same-origin embedding
    delete proxyRes.headers["content-security-policy"];
    delete proxyRes.headers["x-frame-options"];

    res.writeHead(proxyRes.statusCode, proxyRes.headers);
    proxyRes.pipe(res, { end: true });
  });

  proxyReq.on("error", (err) => {
    console.error(`[preview] Error proxying to :${targetPort}:`, err.message);
    res.status(502).send(`
      <html><body style="background:#0a0d14;color:#4a5f84;font-family:monospace;
        display:flex;align-items:center;justify-content:center;height:100vh;margin:0">
        <div style="text-align:center">
          <div style="font-size:48px;opacity:0.2;margin-bottom:16px">⚠️</div>
          <div style="font-size:14px;color:#f87171">App unreachable on port ${targetPort}</div>
          <div style="font-size:11px;margin-top:8px;color:#7a9cc8">${err.message}</div>
          <div style="font-size:11px;margin-top:4px">The app may still be starting up — try reloading in a moment</div>
        </div>
      </body></html>
    `);
  });

  if (req.body && Object.keys(req.body).length > 0) {
    const body = JSON.stringify(req.body);
    proxyReq.setHeader("Content-Type", "application/json");
    proxyReq.setHeader("Content-Length", Buffer.byteLength(body));
    proxyReq.write(body);
  }

  proxyReq.end();
});

// ── FastAPI REST proxy (manual, avoids http-proxy-middleware v3 issues) ───────
app.use("/api", (req, res) => {
  const targetPath = req.url;
  const options = {
    hostname: PYTHON_HOST,
    port: PYTHON_PORT,
    path: targetPath,
    method: req.method,
    headers: { ...req.headers, host: `${PYTHON_HOST}:${PYTHON_PORT}` },
  };

  console.log(`[api] ${req.method} ${targetPath}`);

  const proxyReq = http.request(options, (proxyRes) => {
    res.writeHead(proxyRes.statusCode, proxyRes.headers);
    proxyRes.pipe(res, { end: true });
  });

  proxyReq.on("error", (err) => {
    console.error("[api proxy error]", err.message);
    res.status(502).json({ error: "FastAPI unreachable", detail: err.message });
  });

  if (req.body && Object.keys(req.body).length > 0) {
    const body = JSON.stringify(req.body);
    proxyReq.setHeader("Content-Type", "application/json");
    proxyReq.setHeader("Content-Length", Buffer.byteLength(body));
    proxyReq.write(body);
  }
  proxyReq.end();
});

// ── WebSocket proxy ───────────────────────────────────────────────────────────
const server = http.createServer(app);
const wss    = new WebSocket.Server({ server, path: "/ws" });

wss.on("connection", (clientWs, req) => {
  const sessionId    = req.url.split("/").pop();
  const pythonWsUrl  = `ws://${PYTHON_HOST}:${PYTHON_PORT}/ws/${sessionId}`;

  console.log(`[ws] Proxying session ${sessionId} → ${pythonWsUrl}`);
  const pythonWs = new WebSocket(pythonWsUrl);

  pythonWs.on("open",    ()    => console.log(`[ws] Connected: ${sessionId}`));
  pythonWs.on("message", (d)   => clientWs.readyState === WebSocket.OPEN && clientWs.send(d.toString()));
  pythonWs.on("close",   ()    => clientWs.readyState === WebSocket.OPEN && clientWs.close());
  pythonWs.on("error",   (e)   => console.error(`[ws python] ${sessionId}:`, e.message));

  clientWs.on("message", (d)   => pythonWs.readyState === WebSocket.OPEN && pythonWs.send(d.toString()));
  clientWs.on("close",   ()    => pythonWs.readyState === WebSocket.OPEN && pythonWs.close());
});

server.listen(PORT, () => {
  console.log(`[server] Running on http://localhost:${PORT}`);
  console.log(`[server] Preview proxy: http://localhost:${PORT}/preview/`);
  console.log(`[server] FastAPI: ${PYTHON_API}`);
});