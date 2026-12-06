// src/components/PreviewPanel.jsx
import { useState, useRef, useCallback } from "react";
import { C } from "../theme.js";

const API = "";

export default function PreviewPanel({ data, sessionId, running }) {
  const [applying, setApplying]     = useState(false);
  const [changeInput, setChangeInput] = useState("");
  const [reloadKey, setReloadKey]   = useState(0);
  const iframeRef = useRef(null);

  const appUrl    = data?.appUrl    || null;   // proxy URL for iframe
  const directUrl = data?.directUrl || appUrl; // direct URL for Open button
  const screenshot = data?.screenshot || null;
  const verdict    = data?.verdict   || "";
  const codeFiles  = data?.codeFiles || [];

  function reload() {
    setReloadKey(k => k + 1);
  }

  async function applyChange(e) {
    e.preventDefault();
    if (!changeInput.trim() || !sessionId || applying) return;
    setApplying(true);
    try {
      await fetch(`${API}/api/tasks/change`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionId, change: changeInput.trim() }),
      });
      setChangeInput("");
      // Reload preview after a short delay
      setTimeout(reload, 3000);
    } finally {
      setApplying(false);
    }
  }

  return (
    <div style={{
      width: 400, flexShrink: 0,
      background: C.sidebar,
      borderLeft: `1px solid ${C.border}`,
      display: "flex", flexDirection: "column",
      overflow: "hidden",
    }}>
      {/* Header */}
      <div style={{
        padding: "10px 14px",
        borderBottom: `1px solid ${C.border}`,
        display: "flex", alignItems: "center",
        justifyContent: "space-between", flexShrink: 0,
        background: C.surface,
      }}>
        <div style={{ fontSize: 11, fontWeight: 600, color: C.text }}>
          Live Preview
        </div>
        <div style={{ display: "flex", gap: 6 }}>
          {appUrl && (
            <button onClick={reload} title="Reload preview" style={{
              background: "transparent", border: `1px solid ${C.border}`,
              borderRadius: 5, color: C.textMid, fontSize: 12,
              padding: "2px 8px", cursor: "pointer", transition: "all 0.15s",
            }}
            onMouseEnter={e => e.target.style.borderColor = C.borderHi}
            onMouseLeave={e => e.target.style.borderColor = C.border}>
              ↺
            </button>
          )}
          {directUrl && (
            <a href={directUrl} target="_blank" rel="noreferrer" style={{
              background: "transparent", border: `1px solid ${C.border}`,
              borderRadius: 5, color: C.textMid, fontSize: 10,
              fontFamily: "inherit", padding: "3px 8px",
              textDecoration: "none", transition: "all 0.15s",
            }}
            onMouseEnter={e => { e.target.style.borderColor = C.accent; e.target.style.color = C.text; }}
            onMouseLeave={e => { e.target.style.borderColor = C.border; e.target.style.color = C.textMid; }}>
              Open ↗
            </a>
          )}
        </div>
      </div>

      {/* Preview iframe */}
      <div style={{
        flex: 1, background: "#fff", position: "relative",
        overflow: "hidden", minHeight: 200,
      }}>
        {appUrl ? (
          <iframe
            key={reloadKey}
            ref={iframeRef}
            src={appUrl}
            style={{ width: "100%", height: "100%", border: "none" }}
            title="Live App Preview"
          />
        ) : screenshot ? (
          <img
            src={screenshot}
            alt="App preview"
            style={{ width: "100%", height: "100%", objectFit: "contain", background: C.bg }}
          />
        ) : (
          <div style={{
            height: "100%", display: "flex", flexDirection: "column",
            alignItems: "center", justifyContent: "center",
            gap: 12, background: C.bg, padding: 24, textAlign: "center",
          }}>
            <div style={{ fontSize: 40, opacity: 0.1 }}>🖥</div>
            <div style={{ fontSize: 12, color: C.textMid }}>
              {running ? "App launching..." : "Preview appears when app is running"}
            </div>
            {running && (
              <div style={{ display: "flex", gap: 5 }}>
                {[0, 1, 2].map(i => (
                  <div key={i} style={{
                    width: 6, height: 6, borderRadius: "50%",
                    background: C.accent,
                    animation: `pulse 1.2s ${i * 0.25}s infinite`,
                  }} />
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* URL bar */}
      {directUrl && (
        <div style={{
          padding: "5px 10px", borderTop: `1px solid ${C.border}`,
          background: C.surface, flexShrink: 0,
          display: "flex", alignItems: "center", gap: 6,
        }}>
          <div style={{
            width: 6, height: 6, borderRadius: "50%", flexShrink: 0,
            background: appUrl ? C.green : C.textLow,
            boxShadow: appUrl ? `0 0 5px ${C.green}` : "none",
          }} />
          <div style={{
            flex: 1, fontSize: 10, color: C.accent,
            overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
          }}>
            {directUrl}
          </div>
        </div>
      )}

      {/* Verdict (compact) */}
      {verdict && (
        <div style={{
          padding: "8px 12px",
          borderTop: `1px solid ${C.border}`,
          background: verdict.includes("PASS") ? C.greenDim : "#140505",
          flexShrink: 0, maxHeight: 130, overflowY: "auto",
        }}>
          <div style={{
            fontSize: 9, color: C.textMid, letterSpacing: "0.1em",
            textTransform: "uppercase", marginBottom: 5,
          }}>
            {verdict.includes("PASS") ? "✅" : "⚠️"} Verdict
          </div>
          <div style={{ fontSize: 10, color: C.text, lineHeight: 1.6, whiteSpace: "pre-wrap" }}>
            {verdict.split("\n").slice(0, 7).join("\n")}
          </div>
        </div>
      )}

      {/* Change input */}
      <div style={{
        padding: "10px 12px", borderTop: `1px solid ${C.border}`,
        background: C.surface, flexShrink: 0,
      }}>
        <div style={{
          fontSize: 9, color: C.textLow, letterSpacing: "0.1em",
          textTransform: "uppercase", marginBottom: 7,
        }}>
          Request a change to the preview
        </div>
        <form onSubmit={applyChange} style={{ display: "flex", gap: 6 }}>
          <input
            value={changeInput}
            onChange={e => setChangeInput(e.target.value)}
            placeholder="e.g. make buttons larger, add dark mode..."
            disabled={applying || !sessionId}
            style={{
              flex: 1, background: C.bg, border: `1px solid ${C.border}`,
              borderRadius: 6, color: C.text, fontSize: 10,
              fontFamily: "inherit", padding: "6px 10px", outline: "none",
              transition: "border-color 0.15s",
            }}
            onFocus={e => e.target.style.borderColor = C.accent}
            onBlur={e => e.target.style.borderColor = C.border}
          />
          <button type="submit"
            disabled={applying || !changeInput.trim() || !sessionId}
            style={{
              background: applying ? C.surface : `linear-gradient(135deg, #1a56db, #6d28d9)`,
              border: `1px solid ${applying ? C.border : C.accent}`,
              borderRadius: 6, color: applying ? C.textLow : C.text,
              fontSize: 10, fontFamily: "inherit",
              padding: "6px 12px", cursor: applying ? "not-allowed" : "pointer",
              whiteSpace: "nowrap", transition: "all 0.15s",
            }}>
            {applying ? "..." : "Apply"}
          </button>
        </form>
      </div>
    </div>
  );
}