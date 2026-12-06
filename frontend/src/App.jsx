// src/App.jsx
import { useState, useCallback, useRef, useEffect } from "react";
import Sidebar from "./components/Sidebar";
import MainPanel from "./components/MainPanel";
import PreviewPanel from "./components/PreviewPanel";
import ClarificationModal from "./components/ClarificationModal";
import { useWebSocket } from "./hooks/useWebSocket";
import TaskFilesBrowser from "./components/TaskFilesBrowser";
import { C } from "./theme.js";
export { C };

const API = "";


// Empty session data template
function emptyData() {
  return {
    messages: [], supervisorLog: [], codeFiles: [],
    sandboxResults: [], plan: null, scores: null,
    scoreHistory: [], evalMetrics: null,
    screenshot: null, appUrl: null, directUrl: null,
    verdict: "", status: "Starting...", done: false,
  };
}

export default function App() {
  const [sessions, setSessions]     = useState([]);
  const [activeId, setActiveId]     = useState(null);
  const [wsSessionId, setWsSessionId] = useState(null); // WS connects to THIS
  const [running, setRunning]       = useState(false);
  const [clarifyQ, setClarifyQ]     = useState(null);
  const [pendingSid, setPendingSid] = useState(null);
  const [taskFiles, setTaskFiles] = useState([]);
  // sessionId ref — always current for the WS message handler
  const activeIdRef = useRef(null);

  // All data keyed by real session ID
  const [allData, setAllData] = useState({});

  function patchData(sid, patch) {
    setAllData(prev => ({
      ...prev,
      [sid]: { ...(prev[sid] || emptyData()), ...patch }
    }));
  }

  function appendToArray(sid, key, item) {
    setAllData(prev => {
      const d = prev[sid] || emptyData();
      return { ...prev, [sid]: { ...d, [key]: [...(d[key] || []), item] }};
    });
  }

  // ── WebSocket handler — reads activeIdRef (never stale) ───────────────────
  const handleWsMessage = useCallback((data) => {
    const sid = activeIdRef.current;
    if (!sid) return;

    switch (data.type) {
      case "status":
        patchData(sid, { status: data.text });
        setSessions(prev => prev.map(s =>
          s.id === sid ? { ...s, statusText: data.text } : s
        ));
        break;

      case "session_name":
        setSessions(prev => prev.map(s =>
          s.id === (data.session_id || sid) ? { ...s, name: data.name } : s
        ));
        break;

      case "chat":
        appendToArray(sid, "messages", data);
        break;

      case "supervisor_progress":
        appendToArray(sid, "supervisorLog", {
          message: data.message,
          iteration: data.iteration,
          ts: new Date().toLocaleTimeString(),
        });
        break;

      case "code_update":
        setAllData(prev => {
          const d = prev[sid] || emptyData();
          const files = d.codeFiles || [];
          const idx = files.findIndex(f => f.filename === data.filename);
          const entry = { ...data, ts: new Date().toLocaleTimeString() };
          return {
            ...prev,
            [sid]: {
              ...d,
              codeFiles: idx >= 0
                ? files.map((f, i) => i === idx ? entry : f)
                : [...files, entry],
            }
          };
        });
        break;

      case "sandbox_result":
        appendToArray(sid, "sandboxResults", data);
        break;

      case "project_plan":
        patchData(sid, { plan: data.plan });
        break;

      case "screenshot":
        patchData(sid, { screenshot: data.path });
        break;

      case "app_url":
        patchData(sid, {
          appUrl:    data.url,
          directUrl: data.direct_url || data.url,
        });
        break;
      
      case "restore_context":
        if (data.context?.appUrl) {
          patchData(sid, {
            appUrl:    data.context.appUrl,
            directUrl: data.context.appUrl,
            status:    data.context.status || "Complete",
          });
        }
        break;

      case "files_updated":
        fetch(`${API}/api/sessions/${sid}/files`)
          .then(r => r.json())
          .then(files => setTaskFiles(files))
          .catch(() => {});
        break;

      case "verdict":
        patchData(sid, { verdict: data.text });
        break;

      case "score":
        setAllData(prev => {
          const d = prev[sid] || emptyData();
          return {
            ...prev,
            [sid]: {
              ...d,
              scores: data.scores,
              scoreHistory: [
                ...(d.scoreHistory || []),
                {
                  ...data.scores,
                  goal_score:  data.scores.goal,
                  code_quality: data.scores.quality,
                  ui_fidelity: data.scores.ui,
                }
              ],
            }
          };
        });
        setSessions(prev => prev.map(s =>
          s.id === sid ? { ...s, score: data.scores?.total } : s
        ));
        break;

      case "eval_metrics":
        patchData(sid, { evalMetrics: data.metrics });
        break;

      case "clarification_questions":
        if (data.questions?.length > 0) {
          setClarifyQ(data.questions);
          setPendingSid(data.session_id);
        }
        break;

      case "done":
        setRunning(false);
        patchData(sid, {
          status: `Complete — ${Math.round(data.total || 0)}/100`,
          done: true,
        });
        setSessions(prev => prev.map(s =>
          s.id === sid
            ? { ...s, status: "complete", score: data.total,
                statusText: `Complete — ${Math.round(data.total || 0)}/100` }
            : s
        ));
        break;

      default: break;
    }
  }, []); // no deps — reads from ref

  useWebSocket(wsSessionId, handleWsMessage);

  // ── Start a new task ──────────────────────────────────────────────────────
  async function startNewTask(task) {
    if (!task || task.trim().length < 10 || running) return;
    setRunning(true);

    // 1. Add placeholder to sidebar immediately
    const placeholder = {
      id: "__pending__", task: task.trim(),
      status: "starting", statusText: "Waiting for server...",
      ts: new Date().toISOString(), score: null,
    };
    setSessions(prev => [placeholder, ...prev]);
    setActiveId("__pending__");
    activeIdRef.current = "__pending__";
    setAllData(prev => ({ ...prev, "__pending__": emptyData() }));

    try {
      // 2. Start task on server — get REAL session ID
      const res = await fetch(`${API}/api/tasks/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ task: task.trim(), mode: "interactive" }),
      });
      const { session_id } = await res.json();

      // 3. Set up data store for real session ID
      setAllData(prev => {
        const copy = { ...prev };
        // Move any pending data to real ID
        copy[session_id] = { ...(copy["__pending__"] || emptyData()) };
        delete copy["__pending__"];
        return copy;
      });

      // 4. Update sessions list and active ID
      setSessions(prev => prev.map(s =>
        s.id === "__pending__"
          ? { ...s, id: session_id, status: "running" }
          : s
      ));
      setActiveId(session_id);
      activeIdRef.current = session_id;

      // 5. Connect WebSocket ONLY NOW with the real session ID
      // This is the key fix — WS connects after we have the real ID
      setWsSessionId(session_id);

    } catch (e) {
      console.error("Failed to start task:", e);
      setRunning(false);
      setSessions(prev => prev.filter(s => s.id !== "__pending__"));
    }
  }

  // When user clicks a session in sidebar
  function selectSession(id) {
    setActiveId(id);
    activeIdRef.current = id;
    // Reconnect WS to this session (in case pipeline still running)
    setWsSessionId(id);
  }

  // ── Follow-up message ─────────────────────────────────────────────────────
  async function sendFollowUp(message) {
    const sid = activeIdRef.current;
    if (!sid || !message.trim()) return;
    const d = allData[sid] || {};

    const plan = d.plan;
    const files = (d.codeFiles || []).map(f => f.filename).join(", ");
    const score = d.scores ? `${Math.round(d.scores.total || 0)}/100` : "not scored yet";
    const verdictSnip = d.verdict
      ? d.verdict.split("\n").slice(0, 3).join(" ")
      : "none";

    const context = [
      plan ? `Project: ${plan.project_name} (${plan.frontend_framework}+${plan.backend_framework})` : "",
      files ? `Files: ${files}` : "",
      `Score: ${score}`,
      verdictSnip ? `Last verdict: ${verdictSnip}` : "",
    ].filter(Boolean).join("\n");

    // Show user message immediately
    appendToArray(sid, "messages", {
      type: "chat", agent: "user", role: "user",
      content: message.trim(), iteration: 0,
    });

    await fetch(`${API}/api/tasks/change`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: sid,
        change: `[CONTEXT]\n${context}\n\n[REQUEST]\n${message.trim()}`,
      }),
    });
  }

  async function stopRun() {
    const sid = activeIdRef.current;
    if (!sid) return;
    await fetch(`${API}/api/tasks/stop`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sid }),
    });
    setRunning(false);
    patchData(sid, { status: "Stopped" });
    setSessions(prev => prev.map(s =>
      s.id === sid ? { ...s, status: "stopped" } : s
    ));
  }

  async function deleteSession(sid) {
    const sess = sessions.find(s => s.id === sid);
    const isRunning = sess && !["complete", "failed", "stopped"].includes(sess.status);
    const msg = isRunning
      ? "This task is still RUNNING. Deleting it will stop the process and remove all its files. Continue?"
      : "Delete this task and all its generated files? This cannot be undone.";
    if (!confirm(msg)) return;
    await fetch(`${API}/api/sessions/${sid}`, { method: "DELETE" });
    setSessions(prev => prev.filter(s => s.id !== sid));
    if (activeId === sid) {
      setActiveId(null);
      activeIdRef.current = null;
      setTaskFiles([]);
  }
  }

  async function submitClarify(answers) {
    setClarifyQ(null);
    await fetch(`${API}/api/tasks/clarify`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: pendingSid, answers }),
    });
  }

  async function skipClarify() {
    setClarifyQ(null);
    await fetch(`${API}/api/tasks/skip_clarify`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: pendingSid }),
    });
  }

  // Load history on mount
  useEffect(() => {
    fetch(`${API}/api/sessions`)
      .then(r => r.json())
      .then(data => setSessions(data.map(s => ({
        id: s.id, task: s.task,
        status: s.status, statusText: s.status,
        ts: s.created_at, score: null,
      }))))
      .catch(() => {});
  }, []);

  useEffect(() => {
  if (!activeId || activeId === "__pending__") return;
  fetch(`${API}/api/sessions/${activeId}/files`)
    .then(r => r.json())
    .then(files => setTaskFiles(files))
    .catch(() => {});
  }, [activeId]);

  // Backstop: if a session is running/active but we have no appUrl yet,
  // poll the live endpoint. Covers the case where the app_url WebSocket
  // message was missed during a reconnect race.
  useEffect(() => {
    if (!activeId || activeId === "__pending__") return;
    const current = allData[activeId];
    if (current?.appUrl) return;  // already have it

    let stop = false;
    const poll = async () => {
      try {
        const r = await fetch(`${API}/api/sessions/${activeId}/live`);
        const d = await r.json();
        if (!stop && d.url) {
          patchData(activeId, { appUrl: d.url, directUrl: d.url });
        }
      } catch {}
    };
    // Poll every 3s, up to ~60s
    const id = setInterval(() => {
      const c = allData[activeId];
      if (c?.appUrl) { clearInterval(id); return; }
      poll();
    }, 3000);
    poll();  // immediate first attempt
    return () => { stop = true; clearInterval(id); };
  }, [activeId, allData[activeId]?.appUrl]);

  const activeSession = sessions.find(s => s.id === activeId) || null;
  const activeData    = allData[activeId] || emptyData();

  return (
    <div style={{
      height: "100vh", display: "flex",
      background: C.bg, color: C.text,
      fontFamily: "'JetBrains Mono','Fira Code','Courier New',monospace",
      overflow: "hidden",
    }}>
      <style>{`
        @import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;600;700&display=swap');
        * { box-sizing: border-box; margin: 0; padding: 0; }
        ::-webkit-scrollbar { width: 4px; height: 4px; }
        ::-webkit-scrollbar-track { background: transparent; }
        ::-webkit-scrollbar-thumb { background: ${C.border}; border-radius: 2px; }
        ::-webkit-scrollbar-thumb:hover { background: ${C.borderHi}; }
        @keyframes pulse { 0%,100%{opacity:1} 50%{opacity:0.25} }
        @keyframes slideIn { from{opacity:0;transform:translateY(4px)} to{opacity:1;transform:translateY(0)} }
        input::placeholder, textarea::placeholder { color: ${C.textLow} !important; opacity:1 !important; }
      `}</style>

      <Sidebar
        sessions={sessions}
        activeId={activeId}
        onSelect={selectSession}
        onNewTask={startNewTask}
        onDeleteSession={deleteSession}   // ← add this
        running={running}
      />

      <MainPanel
        session={activeSession}
        data={activeData}
        running={running}
        onStop={stopRun}
        onSendFollowUp={sendFollowUp}
        sessionId={activeId}
      />

      <PreviewPanel
        data={activeData}
        sessionId={activeId}
        running={running}
        taskFiles={taskFiles}             // ← add this
        onDeleteFile={async (filename) => {
          await fetch(`${API}/api/sessions/delete-file`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ session_id: activeId, filename }),
          });
          setTaskFiles(prev => prev.filter(f => f.filename !== filename));
        }}
      />

      {clarifyQ && (
        <ClarificationModal
          questions={clarifyQ}
          onSubmit={submitClarify}
          onSkip={skipClarify}
        />
      )}
    </div>
  );
}