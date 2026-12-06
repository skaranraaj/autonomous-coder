// src/components/TaskFilesBrowser.jsx
// Shows all files for the active task — view, and delete individual files or whole task
import { useState, useEffect } from "react";
import { C } from "../App.jsx";

const API = "";

const LANG_ICON = {
  python: "🐍", javascript: "📜", html: "🌐",
  css: "🎨", json: "📋", text: "📄",
};

function ext(filename) {
  const e = filename.split(".").pop().toLowerCase();
  return { py: "python", js: "javascript", html: "html",
           css: "css", json: "json" }[e] || "text";
}

export default function TaskFilesBrowser({ sessionId, onFileSelect }) {
  const [files, setFiles]       = useState([]);
  const [loading, setLoading]   = useState(false);
  const [deleting, setDeleting] = useState(null);

  function load() {
    if (!sessionId) return;
    setLoading(true);
    fetch(`${API}/api/sessions/${sessionId}/files`)
      .then(r => r.json())
      .then(data => { setFiles(data); setLoading(false); })
      .catch(() => setLoading(false));
  }

  useEffect(() => { load(); }, [sessionId]);

  async function deleteFile(filename) {
    if (!confirm(`Delete ${filename}?`)) return;
    setDeleting(filename);
    await fetch(`${API}/api/sessions/delete-file`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId, filename }),
    });
    setDeleting(null);
    load();
  }

  if (!sessionId) return (
    <div style={{ padding: 20, color: C.textLow, fontSize: 11, textAlign: "center" }}>
      No active session
    </div>
  );

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", overflow: "hidden" }}>
      {/* Header */}
      <div style={{
        display: "flex", alignItems: "center", justifyContent: "space-between",
        padding: "10px 14px", borderBottom: `1px solid ${C.border}`,
        flexShrink: 0,
      }}>
        <div style={{ fontSize: 9, color: C.textMid, letterSpacing: "0.12em", textTransform: "uppercase" }}>
          Task Files {files.length > 0 && `(${files.length})`}
        </div>
        <button onClick={load} style={{
          background: "none", border: "none", color: C.textMid,
          fontSize: 12, cursor: "pointer", padding: "0 4px",
        }} title="Refresh">↺</button>
      </div>

      {/* File list */}
      <div style={{ flex: 1, overflowY: "auto", padding: "8px 0" }}>
        {loading && (
          <div style={{ padding: "20px", textAlign: "center", color: C.textLow, fontSize: 11 }}>
            Loading...
          </div>
        )}
        {!loading && files.length === 0 && (
          <div style={{ padding: "20px", textAlign: "center", color: C.textLow, fontSize: 11 }}>
            No files yet — run a task first
          </div>
        )}
        {files.map(file => {
          const lang = file.language || ext(file.filename);
          const icon = LANG_ICON[lang] || "📄";
          const isDel = deleting === file.filename;
          return (
            <div key={file.filename} style={{
              display: "flex", alignItems: "center", gap: 8,
              padding: "6px 14px",
              borderBottom: `1px solid ${C.border}20`,
              cursor: "pointer",
              transition: "background 0.1s",
            }}
              onMouseEnter={e => e.currentTarget.style.background = C.surfaceHi}
              onMouseLeave={e => e.currentTarget.style.background = "transparent"}
            >
              <span style={{ fontSize: 13 }}>{icon}</span>
              <div style={{ flex: 1, minWidth: 0 }}
                onClick={() => onFileSelect && onFileSelect(file)}>
                <div style={{
                  fontSize: 11, color: C.text,
                  overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
                }}>
                  {file.filename}
                </div>
                <div style={{ fontSize: 9, color: C.textLow, marginTop: 2 }}>
                  {file.label || "generated"} · iter {file.iteration ?? 0}
                </div>
              </div>
              <button
                onClick={() => deleteFile(file.filename)}
                disabled={isDel}
                title="Delete file"
                style={{
                  background: "none", border: "none",
                  color: isDel ? C.textLow : "#f87171",
                  cursor: isDel ? "not-allowed" : "pointer",
                  fontSize: 12, padding: "2px 4px", flexShrink: 0,
                }}
              >
                {isDel ? "…" : "✕"}
              </button>
            </div>
          );
        })}
      </div>
    </div>
  );
}