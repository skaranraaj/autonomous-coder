// src/components/Sidebar.jsx
import { useState, useEffect } from "react";
import { C } from "../theme.js";

const API = "http://localhost:3001";

function FileTree({ sessionId }) {
  const [files, setFiles] = useState(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const res = await fetch(`${API}/api/sessions/${sessionId}/files`);
        const data = await res.json();
        if (!cancelled) setFiles(Array.isArray(data) ? data : []);
      } catch {
        if (!cancelled) setFiles([]);
      }
    })();
    return () => { cancelled = true; };
  }, [sessionId]);

  if (files === null) {
    return <div style={{ fontSize: 9, color: C.textLow, padding: "4px 0 4px 14px" }}>Loading files…</div>;
  }
  if (files.length === 0) {
    return <div style={{ fontSize: 9, color: C.textLow, padding: "4px 0 4px 14px" }}>No files yet</div>;
  }

// AFTER:
  // Build a nested tree from flat file paths
  const root = {};
  for (const f of files) {
    const path = (f.filename || "").replace(/\\/g, "/");
    if (!path) continue;
    const parts = path.split("/");
    let node = root;
    parts.forEach((part, idx) => {
      const isFile = idx === parts.length - 1;
      if (isFile) {
        node[part] = { __file: true, ...f };
      } else {
        node[part] = node[part] || { __dir: true, children: {} };
        node = node[part].children;
      }
    });
  }

  return (
    <div style={{ padding: "2px 0 6px 8px" }}>
      <TreeNode node={root} depth={0} />
    </div>
  );
}

function TreeNode({ node, depth }) {
  // Sort: README first, then folders, then files
  const entries = Object.entries(node).sort(([an, av], [bn, bv]) => {
    if (an.toLowerCase() === "readme.md") return -1;
    if (bn.toLowerCase() === "readme.md") return 1;
    const aDir = av.__dir ? 0 : 1;
    const bDir = bv.__dir ? 0 : 1;
    if (aDir !== bDir) return aDir - bDir;
    return an.localeCompare(bn);
  });

  return (
    <>
      {entries.map(([name, val]) => (
        val.__dir
          ? <TreeFolder key={name} name={name} node={val.children} depth={depth} />
          : <TreeFile   key={name} name={name} file={val} depth={depth} />
      ))}
    </>
  );
}

function TreeFolder({ name, node, depth }) {
  const [open, setOpen] = useState(depth < 1);  // top-level folders open by default
  return (
    <div>
      <div
        onClick={() => setOpen(o => !o)}
        style={{
          fontSize: 9.5, color: C.textMid, fontFamily: "monospace",
          padding: "2px 0", paddingLeft: depth * 12,
          display: "flex", alignItems: "center", gap: 4,
          cursor: "pointer", whiteSpace: "nowrap",
        }}
      >
        <span style={{ opacity: 0.7, width: 8 }}>{open ? "▾" : "▸"}</span>
        <span style={{ opacity: 0.8 }}>📁</span>
        {name}
      </div>
      {open && <TreeNode node={node} depth={depth + 1} />}
    </div>
  );
}

function TreeFile({ name, file, depth }) {
  const isReadme = name.toLowerCase() === "readme.md";
  return (
    <div style={{
      fontSize: 9.5, color: isReadme ? C.accent : C.textMid,
      fontFamily: "monospace", padding: "2px 0",
      paddingLeft: depth * 12 + 12,
      display: "flex", alignItems: "center", gap: 5,
      whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis",
    }}
    title={file.filename}>
      <span style={{ opacity: 0.6 }}>{isReadme ? "📄" : "›"}</span>
      {name}
    </div>
  );
}

function timeAgo(ts) {
  if (!ts) return "";
  const d = new Date(ts);
  const diff = Math.floor((Date.now() - d) / 1000);
  if (diff < 60)    return "just now";
  if (diff < 3600)  return `${Math.floor(diff/60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff/3600)}h ago`;
  return `${Math.floor(diff/86400)}d ago`;
}

const STATUS_DOT = {
  complete:  { color: C.green,  glow: true  },
  running:   { color: C.accent, glow: true  },
  failed:    { color: C.red,    glow: false },
  stopped:   { color: C.textLow,glow: false },
};


export default function Sidebar({ sessions, activeId, onSelect, onNewTask,onDeleteSession, running }) {
  const [newTask, setNewTask] = useState("");
  const [composing, setComposing] = useState(false);
  const [expanded, setExpanded] = useState({});  // sessionId → bool

  function handleNew(e) {
    e.preventDefault();
    if (!newTask.trim() || newTask.trim().length < 10) return;
    onNewTask(newTask.trim());
    setNewTask("");
    setComposing(false);
  }

  return (
    <div style={{
      width: 240, flexShrink: 0,
      background: C.sidebar,
      borderRight: `1px solid ${C.border}`,
      display: "flex", flexDirection: "column",
      overflow: "hidden",
    }}>
      {/* Logo */}
      <div style={{
        padding: "16px 14px",
        borderBottom: `1px solid ${C.border}`,
        display: "flex", alignItems: "center", gap: 10, flexShrink: 0,
      }}>
        <div style={{
          width: 26, height: 26, borderRadius: 7, flexShrink: 0,
          background: `linear-gradient(135deg, ${C.accent}, ${C.purple})`,
          display: "flex", alignItems: "center", justifyContent: "center",
          fontSize: 13, boxShadow: `0 0 14px ${C.accentGlow}`,
        }}>⚡</div>
        <div>
          <div style={{ fontSize: 12, fontWeight: 700, color: C.text, letterSpacing: "-0.02em" }}>
            Autonomous
          </div>
          <div style={{ fontSize: 9, color: C.textMid, letterSpacing: "0.06em" }}>
            CODER
          </div>
        </div>
      </div>

      {/* New project button / composer */}
      <div style={{ padding: "10px 10px 8px", flexShrink: 0 }}>
        {!composing ? (
          <button
            onClick={() => setComposing(true)}
            disabled={running}
            style={{
              width: "100%", background: C.accentDim,
              border: `1px solid ${C.borderHi}`,
              borderRadius: 8, color: C.accent,
              fontSize: 11, fontFamily: "inherit", fontWeight: 600,
              padding: "8px 12px", cursor: running ? "not-allowed" : "pointer",
              display: "flex", alignItems: "center", gap: 8,
              opacity: running ? 0.5 : 1, transition: "all 0.15s",
            }}
            onMouseEnter={e => !running && (e.currentTarget.style.background = C.accent + "25")}
            onMouseLeave={e => (e.currentTarget.style.background = C.accentDim)}
          >
            <span style={{ fontSize: 14 }}>+</span>
            New project
          </button>
        ) : (
          <form onSubmit={handleNew}>
            <textarea
              autoFocus
              value={newTask}
              onChange={e => setNewTask(e.target.value)}
              placeholder="Describe what you want to build..."
              rows={4}
              style={{
                width: "100%", background: C.surface,
                border: `1px solid ${C.accent}`,
                borderRadius: 8, color: C.text, fontSize: 11,
                fontFamily: "inherit", padding: "8px 10px",
                resize: "none", outline: "none", lineHeight: 1.6,
              }}
              onKeyDown={e => {
                if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) handleNew(e);
                if (e.key === "Escape") { setComposing(false); setNewTask(""); }
              }}
            />
            <div style={{ display: "flex", gap: 6, marginTop: 6 }}>
              <button type="submit"
                disabled={newTask.trim().length < 10}
                style={{
                  flex: 1, background: `linear-gradient(135deg, #1a56db, #6d28d9)`,
                  border: `1px solid ${C.accent}`, borderRadius: 6,
                  color: C.text, fontSize: 10, fontFamily: "inherit",
                  fontWeight: 700, padding: "6px 0",
                  cursor: newTask.trim().length < 10 ? "not-allowed" : "pointer",
                  opacity: newTask.trim().length < 10 ? 0.4 : 1,
                }}>
                Build ⚡
              </button>
              <button type="button"
                onClick={() => { setComposing(false); setNewTask(""); }}
                style={{
                  background: "transparent", border: `1px solid ${C.border}`,
                  borderRadius: 6, color: C.textMid, fontSize: 10,
                  fontFamily: "inherit", padding: "6px 10px", cursor: "pointer",
                }}>
                Cancel
              </button>
            </div>
          </form>
        )}
      </div>

      {/* Session list */}
      <div style={{
        fontSize: 9, color: C.textLow, letterSpacing: "0.12em",
        textTransform: "uppercase", padding: "4px 14px 6px",
      }}>
        Projects
      </div>

      <div style={{ flex: 1, overflowY: "auto" }}>
        {sessions.length === 0 ? (
          <div style={{
            padding: "24px 14px", color: C.textLow, fontSize: 10,
            textAlign: "center", lineHeight: 1.7,
          }}>
            No projects yet.<br />Create one above.
          </div>
        ) : sessions.map(s => {
          const active = s.id === activeId;
          const dotStyle = STATUS_DOT[s.status] || STATUS_DOT["running"];
          const isRunning = !["complete", "failed", "stopped"].includes(s.status);
          const isExpanded = !!expanded[s.id];
          const displayName = s.name || s.task;

          return (
            <div key={s.id} style={{
              borderLeft: active ? `2px solid ${C.accent}` : "2px solid transparent",
              background: active ? C.surfaceHi : "transparent",
            }}>
              <div
                onClick={() => onSelect(s.id)}
                style={{
                  padding: "9px 12px",
                  cursor: "pointer", transition: "all 0.12s",
                  display: "flex", flexDirection: "column", gap: 4,
                }}
                onMouseEnter={e => !active && (e.currentTarget.parentElement.style.background = C.surface)}
                onMouseLeave={e => !active && (e.currentTarget.parentElement.style.background = "transparent")}
              >
                <div style={{
                  fontSize: 11, color: active ? C.text : C.textMid,
                  fontWeight: active ? 600 : 500,
                  lineHeight: 1.4,
                  display: "-webkit-box", WebkitLineClamp: 2,
                  WebkitBoxOrient: "vertical", overflow: "hidden",
                }}
                title={s.task}>
                  {displayName}
                </div>

                <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  <div style={{
                    width: 5, height: 5, borderRadius: "50%",
                    background: dotStyle.color,
                    boxShadow: dotStyle.glow && isRunning ? `0 0 6px ${dotStyle.color}` : "none",
                    animation: isRunning ? "pulse 1.5s infinite" : "none",
                    flexShrink: 0,
                  }} />
                  <div style={{ fontSize: 9, color: C.textLow }}>
                    {isRunning ? s.status : timeAgo(s.ts)}
                  </div>
                  {s.score != null && (
                    <div style={{
                      marginLeft: "auto", fontSize: 9, fontWeight: 700,
                      color: s.score >= 70 ? C.green : s.score >= 40 ? C.amber : C.red,
                    }}>
                      {Math.round(s.score)}
                    </div>
                  )}
                  <button
                    onClick={e => {
                      e.stopPropagation();
                      setExpanded(prev => ({ ...prev, [s.id]: !prev[s.id] }));
                    }}
                    title="Show files"
                    style={{
                      marginLeft: s.score != null ? 4 : "auto",
                      background: "none", border: "none",
                      color: C.textMid, fontSize: 9,
                      cursor: "pointer", padding: "0 2px", lineHeight: 1,
                      whiteSpace: "nowrap",
                    }}
                  >
                    {isExpanded ? "▼ files" : "▸ files"}
                  </button>
                  {onDeleteSession && (
                    <button
                      onClick={e => { e.stopPropagation(); onDeleteSession(s.id); }}
                      title={isRunning ? "Stop & delete running task" : "Delete task"}
                      style={{
                        background: "none", border: "none",
                        color: "#f87171", fontSize: 10,
                        cursor: "pointer", padding: "0 2px",
                        opacity: 0.5, lineHeight: 1,
                      }}
                      onMouseEnter={e => e.currentTarget.style.opacity = 1}
                      onMouseLeave={e => e.currentTarget.style.opacity = 0.5}
                    >
                      ✕
                    </button>
                  )}
                </div>
              </div>

              {isExpanded && (
                <div style={{ borderTop: `1px solid ${C.border}` }}>
                  <FileTree sessionId={s.id} />
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}