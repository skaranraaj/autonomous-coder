// src/components/MainPanel.jsx
import { useEffect, useRef, useState } from "react";
import { C } from "../theme.js";

// Agent colour config
const AGENTS = {
  supervisor: { color: C.purple, bg: "#140d22", icon: "🧠" },
  generator:  { color: C.cyan, bg: "#061a18", icon: "⚡" },
  reviewer:   { color: C.green, bg: "#071a0f", icon: "🔍" },
  browser:    { color: C.orange, bg: "#1a0d04", icon: "🌐" },
  evaluator:  { color: C.amber, bg: "#1a1104", icon: "📊" },
  senior_dev:  { color: "#f472b6", label: "senior dev", bg: "#1a040d", icon: "👩‍💻" },
  user:       { color: C.accent, bg: "#0a1628", icon: "👤" },
  system:     { color: C.textLow, bg: "#0d1526", icon: "⚙" },
};

const LANG_EXT = {
  python: "py", javascript: "js", typescript: "ts",
  html: "html", css: "css", sql: "sql", yaml: "yaml",
};

function AgentMessage({ msg }) {
  const a = AGENTS[msg.agent] || AGENTS.system;
  return (
    <div style={{ display: "flex", gap: 10, animation: "slideIn 0.2s ease", marginBottom: 16 }}>
      {/* Icon */}
      <div style={{
        width: 28, height: 28, borderRadius: 7, flexShrink: 0,
        background: a.bg, border: `1px solid ${a.color}30`,
        display: "flex", alignItems: "center", justifyContent: "center",
        fontSize: 13, marginTop: 2,
      }}>
        {a.icon}
      </div>
      {/* Bubble */}
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{
          fontSize: 9, color: a.color, fontWeight: 700,
          letterSpacing: "0.1em", textTransform: "uppercase",
          marginBottom: 5, display: "flex", gap: 8, alignItems: "center",
        }}>
          {msg.agent}
          <span style={{ color: C.textLow, fontWeight: 400, textTransform: "none", fontSize: 9 }}>
            {msg.role}
          </span>
          {msg.iteration !== undefined && (
            <span style={{ color: C.textLow, fontWeight: 400 }}>
              iter {msg.iteration + 1}
            </span>
          )}
        </div>
        <div style={{
          background: a.bg, border: `1px solid ${a.color}25`,
          borderLeft: `3px solid ${a.color}`,
          borderRadius: "0 8px 8px 0",
          padding: "10px 14px",
          fontSize: 12, color: C.text, lineHeight: 1.7,
          whiteSpace: "pre-wrap", wordBreak: "break-word",
        }}>
          {msg.content}
        </div>
      </div>
    </div>
  );
}

function SupervisorLine({ entry }) {
  const isDone  = entry.message.includes("✓") || entry.message.includes("PASS") || entry.message.includes("Complete");
  const isError = entry.message.toLowerCase().includes("error") || entry.message.includes("FAIL");
  const color   = isError ? C.red : isDone ? C.green : C.textMid;
  return (
    <div style={{
      display: "flex", gap: 8, fontSize: 10, lineHeight: 1.5,
      padding: "3px 0", animation: "slideIn 0.15s ease",
    }}>
      <span style={{ color: C.textLow, fontSize: 9, flexShrink: 0, paddingTop: 1 }}>
        {entry.ts}
      </span>
      <span style={{ color, flex: 1 }}>
        {!isDone && !isError && (
          <span style={{
            display: "inline-block", width: 5, height: 5,
            borderRadius: "50%", background: C.accent,
            marginRight: 6, verticalAlign: "middle",
            animation: "pulse 1.2s infinite",
          }} />
        )}
        {isDone ? "✓ " : isError ? "✗ " : ""}{entry.message}
      </span>
    </div>
  );
}

function CodeBlock({ file }) {
  const [copied, setCopied] = useState(false);
  const lines = file.code ? file.code.split("\n") : [];
  const lang  = file.language || "python";

  function copy() {
    navigator.clipboard.writeText(file.code);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  }

  return (
    <div style={{
      background: "#0a0d14", border: `1px solid ${C.border}`,
      borderRadius: 10, overflow: "hidden",
      marginBottom: 12, animation: "slideIn 0.2s ease",
    }}>
      {/* File header */}
      <div style={{
        display: "flex", alignItems: "center", justifyContent: "space-between",
        padding: "8px 14px",
        background: C.surface, borderBottom: `1px solid ${C.border}`,
      }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <span style={{
            fontSize: 9, color: C.accent, background: C.accentDim,
            border: `1px solid ${C.accent}40`,
            borderRadius: 4, padding: "1px 6px", fontWeight: 700,
          }}>
            {LANG_EXT[lang] || lang}
          </span>
          <span style={{ fontSize: 11, color: C.text, fontWeight: 600 }}>
            {file.filename}
          </span>
          <span style={{ fontSize: 9, color: C.textLow }}>
            {file.label}
          </span>
          <span style={{ fontSize: 9, color: C.textLow }}>
            {lines.length} lines
          </span>
        </div>
        <button onClick={copy} style={{
          background: copied ? C.greenDim : "transparent",
          border: `1px solid ${copied ? C.green : C.border}`,
          borderRadius: 5, color: copied ? C.green : C.textMid,
          fontSize: 9, fontFamily: "inherit",
          padding: "3px 10px", cursor: "pointer", transition: "all 0.2s",
        }}>
          {copied ? "Copied ✓" : "Copy"}
        </button>
      </div>
      {/* Code */}
      <div style={{
        maxHeight: 360, overflowY: "auto", overflowX: "auto",
        fontSize: 11, lineHeight: 1.65, padding: "10px 0",
      }}>
        {lines.slice(0, 200).map((line, i) => (
          <div key={i} style={{ display: "flex", padding: "0 14px" }}
            onMouseEnter={e => e.currentTarget.style.background = C.surfaceHi}
            onMouseLeave={e => e.currentTarget.style.background = "transparent"}>
            <span style={{
              color: C.textLow, width: 36, flexShrink: 0,
              textAlign: "right", paddingRight: 14,
              fontSize: 10, userSelect: "none",
            }}>
              {i + 1}
            </span>
            <span style={{
              color: getLineColor(line, lang),
              whiteSpace: "pre", flex: 1,
            }}>
              {line || " "}
            </span>
          </div>
        ))}
        {lines.length > 200 && (
          <div style={{ padding: "8px 14px", color: C.textLow, fontSize: 10 }}>
            … {lines.length - 200} more lines
          </div>
        )}
      </div>
    </div>
  );
}

function getLineColor(line, lang) {
  const t = line.trimStart();
  if (lang === "python") {
    if (t.startsWith("#")) return "#4a6888";
    if (/^(def |class |import |from |return |if |elif |else:|for |while |with |try:|except|finally:|raise |async |await )/.test(t))
      return "#7dd3fc";
    if (/^("""|\'\'\')/.test(t)) return "#86efac";
  } else if (lang === "javascript" || lang === "typescript") {
    if (t.startsWith("//") || t.startsWith("/*")) return "#4a6888";
    if (/^(const |let |var |function |class |import |export |return |if |else|for |while |async |await )/.test(t))
      return "#7dd3fc";
  } else if (lang === "html") {
    if (t.startsWith("<")) return "#fb923c";
  } else if (lang === "css") {
    if (t.includes("{") || t.includes("}")) return "#c084fc";
  }
  return C.text;
}

function SandboxBadge({ result }) {
  if (result.skipped) {
    return (
      <div style={{
        display: "inline-flex", alignItems: "center", gap: 6,
        background: C.accentDim, border: `1px solid ${C.accent}40`,
        borderRadius: 6, padding: "3px 10px",
        fontSize: 10, color: C.textMid,
      }}>
        ⏭ Sandbox skipped — web app (tested via browser)
      </div>
    );
  }
  const passed = result.success;
  return (
    <div style={{
      display: "inline-flex", alignItems: "center", gap: 8,
      background: passed ? C.greenDim : "#1a0505",
      border: `1px solid ${passed ? C.green : C.red}40`,
      borderRadius: 6, padding: "4px 12px",
      fontSize: 10, color: passed ? C.green : C.red,
    }}>
      {passed ? "✓" : "✗"}
      Sandbox round {result.round}: {passed ? `passed in ${result.runtime}s` : result.error_message}
      {result.error_line && ` (line ${result.error_line})`}
    </div>
  );
}

function PlanSummary({ plan }) {
  if (!plan) return null;
  return (
    <div style={{
      background: C.surface, border: `1px solid ${C.border}`,
      borderRadius: 10, padding: 16, marginBottom: 16,
      animation: "slideIn 0.2s ease",
    }}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 12 }}>
        <span style={{ fontSize: 16 }}>🏗</span>
        <div>
          <div style={{ fontSize: 13, fontWeight: 700, color: C.text }}>
            {plan.project_name}
          </div>
          <div style={{ fontSize: 10, color: C.textMid, marginTop: 2 }}>
            {plan.frontend_framework} + {plan.backend_framework} · Port {plan.port}
          </div>
        </div>
      </div>
      <div style={{ fontSize: 11, color: C.textMid, lineHeight: 1.7, marginBottom: 12 }}>
        {plan.architecture_notes}
      </div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
        {(plan.files || []).map((f, i) => (
          <div key={i} style={{
            fontSize: 9, color: C.textMid,
            background: C.bg, border: `1px solid ${C.border}`,
            borderRadius: 5, padding: "2px 8px",
          }}>
            {f.path}
          </div>
        ))}
      </div>
    </div>
  );
}

function ScoreBanner({ scores }) {
  if (!scores) return null;
  const total = scores.total || 0;
  const color = total >= 70 ? C.green : total >= 40 ? C.amber : C.red;
  return (
    <div style={{
      background: C.surface, border: `1px solid ${color}40`,
      borderRadius: 10, padding: "12px 16px",
      display: "flex", alignItems: "center", gap: 20, marginBottom: 16,
      animation: "slideIn 0.2s ease",
    }}>
      <div>
        <div style={{ fontSize: 22, fontWeight: 700, color, lineHeight: 1 }}>
          {Math.round(total)}
        </div>
        <div style={{ fontSize: 9, color: C.textLow, marginTop: 2 }}>/ 100</div>
      </div>
      <div style={{ flex: 1, display: "flex", gap: 16 }}>
        {[
          ["Goal",    scores.goal,    "#818cf8"],
          ["Quality", scores.quality, C.green],
          ["UI",      scores.ui,      C.orange],
        ].map(([label, val, col]) => (
          <div key={label} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <div style={{ fontSize: 9, color: C.textLow }}>{label}</div>
            <div style={{ fontSize: 12, fontWeight: 700, color: col }}>
              {Math.round(val || 0)}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export default function MainPanel({ session, data, running, onStop, onSendFollowUp, sessionId }) {
  const bottomRef = useRef(null);
  const [input, setInput] = useState("");
  const [showAgentsModal, setShowAgentsModal] = useState(false);
  const [showMetricsModal, setShowMetricsModal] = useState(false);
  const [activeFilter, setActiveFilter] = useState("all");

  // Build a unified timeline from all events
  const timeline = buildTimeline(data);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [timeline.length]);

  function handleSend(e) {
    e.preventDefault();
    if (!input.trim() || !sessionId) return;
    onSendFollowUp(input.trim());
    setInput("");
  }

  if (!session) {
    return (
      <div style={{
        flex: 1, display: "flex", flexDirection: "column",
        alignItems: "center", justifyContent: "center",
        background: C.bg, gap: 16, color: C.textLow,
      }}>
        <div style={{ fontSize: 48, opacity: 0.15 }}>⚡</div>
        <div style={{ fontSize: 14, color: C.textMid }}>Select a project or create a new one</div>
        <div style={{ fontSize: 11, color: C.textLow, maxWidth: 300, textAlign: "center", lineHeight: 1.7 }}>
          The agent will design the architecture, generate all files,
          test them in sandbox, and launch a live preview.
        </div>
      </div>
    );
  }

  return (
    <div style={{
      flex: 1, display: "flex", flexDirection: "column",
      background: C.bg, overflow: "hidden", minWidth: 0,
    }}>
      {/* Header */}
      <div style={{
        padding: "12px 20px",
        borderBottom: `1px solid ${C.border}`,
        display: "flex", alignItems: "center",
        justifyContent: "space-between", flexShrink: 0,
        background: C.surface,
      }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{
            fontSize: 13, fontWeight: 600, color: C.text,
            overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
          }}>
            {session.task}
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 3 }}>
            {running && (
              <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
                <div style={{
                  width: 5, height: 5, borderRadius: "50%",
                  background: C.accent, animation: "pulse 1.4s infinite",
                }} />
                <span style={{ fontSize: 10, color: C.accent }}>
                  {data.status || "Running..."}
                </span>
              </div>
            )}
            {!running && (
              <span style={{ fontSize: 10, color: C.textLow }}>
                {data.status || "Idle"}
              </span>
            )}
          </div>
        </div>
        <div style={{ display: "flex", gap: 8, flexShrink: 0 }}>
          <button onClick={() => setShowAgentsModal(true)} style={{
            background: "transparent", border: `1px solid ${C.border}`,
            borderRadius: 6, color: C.textMid, fontSize: 10,
            fontFamily: "inherit", padding: "4px 10px", cursor: "pointer",
            transition: "all 0.15s",
          }}
          onMouseEnter={e => e.target.style.borderColor = C.borderHi}
          onMouseLeave={e => e.target.style.borderColor = C.border}>
            🤖 Agents
          </button>
          <button onClick={() => setShowMetricsModal(true)} style={{
            background: "transparent", border: `1px solid ${C.border}`,
            borderRadius: 6, color: C.textMid, fontSize: 10,
            fontFamily: "inherit", padding: "4px 10px", cursor: "pointer",
            transition: "all 0.15s",
          }}
          onMouseEnter={e => e.target.style.borderColor = C.borderHi}
          onMouseLeave={e => e.target.style.borderColor = C.border}>
            📊 Metrics
          </button>
          {running && (
            <button onClick={onStop} style={{
              background: "transparent", border: "1px solid #7f1d1d",
              borderRadius: 6, color: C.red, fontSize: 10,
              fontFamily: "inherit", padding: "4px 10px", cursor: "pointer",
            }}>
              ■ Stop
            </button>
          )}
        </div>
      </div>

      {/* Timeline scroll area */}
      <div style={{ flex: 1, overflowY: "auto", padding: "20px 24px" }}>

        {/* Project plan summary */}
        <PlanSummary plan={data.plan} />

        {/* Timeline events */}
        {timeline.map((item, i) => {
          if (item.type === "message") {
            return <AgentMessage key={i} msg={item.data} />;
          }
          if (item.type === "supervisor") {
            return <SupervisorLine key={i} entry={item.data} />;
          }
          if (item.type === "code") {
            return <CodeBlock key={i} file={item.data} />;
          }
          if (item.type === "sandbox") {
            return (
              <div key={i} style={{ marginBottom: 8 }}>
                <SandboxBadge result={item.data} />
              </div>
            );
          }
          if (item.type === "score") {
            return <ScoreBanner key={i} scores={item.data} />;
          }
          return null;
        })}

        <div ref={bottomRef} />
      </div>

      {/* Follow-up input */}
      <div style={{
        padding: "12px 20px",
        borderTop: `1px solid ${C.border}`,
        background: C.surface, flexShrink: 0,
      }}>
        <form onSubmit={handleSend} style={{ display: "flex", gap: 10, alignItems: "flex-end" }}>
          <div style={{ flex: 1, position: "relative" }}>
            <textarea
              value={input}
              onChange={e => setInput(e.target.value)}
              disabled={!sessionId}
              placeholder={
                sessionId
                  ? "Ask the agent to make changes, add features, fix issues..."
                  : "Select or create a project to get started"
              }
              rows={2}
              style={{
                width: "100%", background: C.bg,
                border: `1px solid ${C.border}`, borderRadius: 8,
                color: C.text, fontSize: 12, fontFamily: "inherit",
                padding: "10px 12px", resize: "none", outline: "none",
                lineHeight: 1.6, transition: "border-color 0.2s",
              }}
              onFocus={e => e.target.style.borderColor = C.accent}
              onBlur={e => e.target.style.borderColor = C.border}
              onKeyDown={e => {
                if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) handleSend(e);
              }}
            />
            <div style={{
              position: "absolute", bottom: 8, right: 10,
              fontSize: 9, color: C.textLow,
            }}>
              ⌘↵ to send
            </div>
          </div>
          <button type="submit"
            disabled={!input.trim() || !sessionId}
            style={{
              background: !input.trim() || !sessionId
                ? C.surface
                : `linear-gradient(135deg, #1a56db, #6d28d9)`,
              border: `1px solid ${!input.trim() || !sessionId ? C.border : C.accent}`,
              borderRadius: 8, color: !input.trim() || !sessionId ? C.textLow : C.text,
              fontSize: 12, fontFamily: "inherit", fontWeight: 700,
              padding: "10px 16px", cursor: !input.trim() || !sessionId ? "not-allowed" : "pointer",
              transition: "all 0.2s", flexShrink: 0, alignSelf: "stretch",
            }}>
            Send
          </button>
        </form>
      </div>

      {/* Agents modal */}
      {showAgentsModal && (
        <Modal title="🤖 Agent conversation" onClose={() => setShowAgentsModal(false)}>
          <div style={{ display: "flex", gap: 6, marginBottom: 14, flexWrap: "wrap" }}>
            {["all", ...Object.keys(AGENTS)].map(a => (
              <button key={a} onClick={() => setActiveFilter(a)} style={{
                background: activeFilter === a ? AGENTS[a]?.bg || C.accentDim : "transparent",
                border: `1px solid ${activeFilter === a ? AGENTS[a]?.color || C.accent : C.border}`,
                borderRadius: 5, color: activeFilter === a ? AGENTS[a]?.color || C.text : C.textMid,
                fontSize: 9, fontFamily: "inherit", padding: "3px 10px",
                cursor: "pointer", textTransform: "uppercase", letterSpacing: "0.08em",
              }}>{a}</button>
            ))}
          </div>
          {(data.messages || [])
            .filter(m => activeFilter === "all" || m.agent === activeFilter)
            .map((m, i) => <AgentMessage key={i} msg={m} />)
          }
        </Modal>
      )}

      {/* Metrics modal */}
      {showMetricsModal && (
        <Modal title="📊 Evaluation metrics" onClose={() => setShowMetricsModal(false)}>
          <MetricsContent
            scores={data.scores}
            scoreHistory={data.scoreHistory}
            evalMetrics={data.evalMetrics}
          />
        </Modal>
      )}
    </div>
  );
}

function buildTimeline(data) {
  if (!data) return [];
  const items = [];

  // Interleave: supervisor log + messages + code + sandbox + scores
  // Each has a rough order based on when it appears
  const messages     = data.messages || [];
  const supervisorLog = data.supervisorLog || [];
  const codeFiles    = data.codeFiles || [];
  const sandboxResults = data.sandboxResults || [];
  const scores       = data.scores;

  // Combine all events — supervisor lines go inline
  let msgIdx = 0;
  let supIdx = 0;
  let codeShown = new Set();
  let sandboxShown = new Set();

  // Simple approach: supervisor lines between messages
  for (const msg of messages) {
    // Add any supervisor lines that precede this message conceptually
    items.push({ type: "message", data: msg });
  }

  // Supervisor log as a block after messages (or interspersed)
  for (const entry of supervisorLog) {
    items.push({ type: "supervisor", data: entry });
  }

  // Code files
  for (const file of codeFiles) {
    items.push({ type: "code", data: file });
  }

  // Sandbox results
  for (const result of sandboxResults) {
    items.push({ type: "sandbox", data: result });
  }

  // Score banner at end if available
  if (scores) {
    items.push({ type: "score", data: scores });
  }

  return items;
}

function Modal({ title, onClose, children }) {
  return (
    <div style={{
      position: "fixed", inset: 0, background: "rgba(0,0,0,0.7)",
      backdropFilter: "blur(4px)",
      display: "flex", alignItems: "center", justifyContent: "center",
      zIndex: 100,
    }}
    onClick={onClose}>
      <div style={{
        background: C.surface, border: `1px solid ${C.border}`,
        borderRadius: 12, width: "min(720px, 90vw)",
        maxHeight: "80vh", display: "flex", flexDirection: "column",
        boxShadow: "0 24px 80px rgba(0,0,0,0.6)",
      }}
      onClick={e => e.stopPropagation()}>
        <div style={{
          padding: "14px 20px", borderBottom: `1px solid ${C.border}`,
          display: "flex", justifyContent: "space-between", alignItems: "center",
          flexShrink: 0,
        }}>
          <div style={{ fontSize: 13, fontWeight: 600, color: C.text }}>{title}</div>
          <button onClick={onClose} style={{
            background: "none", border: "none", color: C.textMid,
            cursor: "pointer", fontSize: 20, lineHeight: 1, padding: "0 4px",
          }}>×</button>
        </div>
        <div style={{ overflowY: "auto", flex: 1, padding: 20 }}>
          {children}
        </div>
      </div>
    </div>
  );
}

function MetricsContent({ scores, scoreHistory, evalMetrics }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {/* Score bars */}
      {scores && (
        <div>
          <div style={{ fontSize: 10, color: C.textLow, letterSpacing: "0.1em", textTransform: "uppercase", marginBottom: 12 }}>
            Performance
          </div>
          {[
            ["Goal",      scores.goal,    "#818cf8"],
            ["Quality",   scores.quality, C.green],
            ["UI Fidelity", scores.ui,    C.orange],
            ["Efficiency", scores.penalty, C.cyan],
            ["Total",     scores.total,   C.amber],
          ].map(([label, val, color]) => {
            const pct = Math.min(100, Math.max(0, val || 0));
            const tc  = pct >= 70 ? C.green : pct >= 40 ? C.amber : C.red;
            return (
              <div key={label} style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 10 }}>
                <div style={{ width: 90, fontSize: 11, color: C.textMid }}>{label}</div>
                <div style={{ flex: 1, background: C.bg, borderRadius: 3, height: 5, overflow: "hidden" }}>
                  <div style={{ width: `${pct}%`, height: "100%", background: color, borderRadius: 3, transition: "width 0.6s" }} />
                </div>
                <div style={{ width: 36, textAlign: "right", fontSize: 12, fontWeight: 700, color: tc }}>
                  {Math.round(pct)}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* DeepEval metrics */}
      {evalMetrics && (
        <div>
          <div style={{ fontSize: 10, color: C.textLow, letterSpacing: "0.1em", textTransform: "uppercase", marginBottom: 12 }}>
            DeepEval
          </div>
          {[
            ["Groundedness",     evalMetrics.groundedness_score,  "#818cf8"],
            ["Anti-hallucination", evalMetrics.hallucination_score, C.green],
            ["Recall",           evalMetrics.recall_score,        C.cyan],
            ["Coherence",        evalMetrics.coherence_score,     C.purple],
            ["Safety",           evalMetrics.safety_score,        C.orange],
          ].map(([label, val, color]) => {
            const pct = Math.min(100, Math.max(0, val || 0));
            const tc  = pct >= 70 ? C.green : pct >= 40 ? C.amber : C.red;
            return (
              <div key={label} style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 10 }}>
                <div style={{ width: 140, fontSize: 11, color: C.textMid }}>{label}</div>
                <div style={{ flex: 1, background: C.bg, borderRadius: 3, height: 5, overflow: "hidden" }}>
                  <div style={{ width: `${pct}%`, height: "100%", background: color, borderRadius: 3, transition: "width 0.6s" }} />
                </div>
                <div style={{ width: 36, textAlign: "right", fontSize: 12, fontWeight: 700, color: tc }}>
                  {Math.round(pct)}
                </div>
              </div>
            );
          })}

          {/* Guardrail */}
          <div style={{
            marginTop: 12, display: "inline-flex", alignItems: "center", gap: 8,
            background: evalMetrics.guardrail_pass ? C.greenDim : "#1a0505",
            border: `1px solid ${evalMetrics.guardrail_pass ? C.green : C.red}40`,
            borderRadius: 6, padding: "4px 12px",
            fontSize: 10, color: evalMetrics.guardrail_pass ? C.green : C.red, fontWeight: 700,
          }}>
            {evalMetrics.guardrail_pass ? "✓ GUARDRAILS PASS" : "✗ GUARDRAILS FAIL"}
          </div>
        </div>
      )}

      {!scores && !evalMetrics && (
        <div style={{ color: C.textLow, fontSize: 11, textAlign: "center", padding: 32 }}>
          Metrics appear after the first iteration completes
        </div>
      )}
    </div>
  );
}