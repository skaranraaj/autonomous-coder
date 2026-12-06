// src/components/ClarificationModal.jsx
import { useState } from "react";
import { C } from "../theme.js";

export default function ClarificationModal({ questions, onSubmit, onSkip }) {
  const [answers, setAnswers] = useState(
    Object.fromEntries(questions.map(q => [q, ""]))
  );

  function handleSubmit() {
    const filled = Object.fromEntries(
      Object.entries(answers).filter(([, v]) => v.trim())
    );
    onSubmit(filled);
  }

  return (
    <div style={{
      position: "fixed", inset: 0, background: "rgba(0,0,0,0.75)",
      backdropFilter: "blur(6px)",
      display: "flex", alignItems: "center", justifyContent: "center",
      zIndex: 200,
    }}>
      <div style={{
        background: C.surface, border: `1px solid ${C.border}`,
        borderRadius: 14, width: 480,
        boxShadow: "0 32px 80px rgba(0,0,0,0.7)",
        overflow: "hidden",
        animation: "slideIn 0.2s ease",
      }}>
        <div style={{
          padding: "18px 20px", borderBottom: `1px solid ${C.border}`,
          display: "flex", gap: 12, alignItems: "center",
        }}>
          <div style={{
            width: 34, height: 34, borderRadius: 9,
            background: `linear-gradient(135deg, #1a56db, #6d28d9)`,
            display: "flex", alignItems: "center", justifyContent: "center",
            fontSize: 16, boxShadow: `0 0 16px ${C.accentGlow}`,
          }}>💬</div>
          <div>
            <div style={{ fontSize: 13, fontWeight: 700, color: C.text }}>
              A few quick questions
            </div>
            <div style={{ fontSize: 10, color: C.textMid, marginTop: 2 }}>
              Help the architect build exactly what you need
            </div>
          </div>
        </div>

        <div style={{ padding: "18px 20px", display: "flex", flexDirection: "column", gap: 14 }}>
          {questions.map((q, i) => (
            <div key={i}>
              <label style={{
                fontSize: 11, color: C.text, display: "block",
                marginBottom: 6, lineHeight: 1.5,
              }}>
                {q}
              </label>
              <input
                value={answers[q]}
                onChange={e => setAnswers(prev => ({ ...prev, [q]: e.target.value }))}
                onKeyDown={e => e.key === "Enter" && handleSubmit()}
                placeholder="Your answer..."
                style={{
                  width: "100%", background: C.bg,
                  border: `1px solid ${C.border}`, borderRadius: 7,
                  color: C.text, fontSize: 12, fontFamily: "inherit",
                  padding: "8px 12px", outline: "none", transition: "border-color 0.15s",
                }}
                onFocus={e => e.target.style.borderColor = C.accent}
                onBlur={e => e.target.style.borderColor = C.border}
              />
            </div>
          ))}
        </div>

        <div style={{
          padding: "14px 20px", borderTop: `1px solid ${C.border}`,
          display: "flex", gap: 10, justifyContent: "flex-end",
        }}>
          <button onClick={onSkip} style={{
            background: "transparent", border: `1px solid ${C.border}`,
            borderRadius: 7, color: C.textMid, fontSize: 11,
            fontFamily: "inherit", padding: "8px 16px", cursor: "pointer",
          }}>
            Skip — just build it
          </button>
          <button onClick={handleSubmit} style={{
            background: `linear-gradient(135deg, #1a56db, #6d28d9)`,
            border: `1px solid ${C.accent}`, borderRadius: 7,
            color: C.text, fontSize: 11, fontFamily: "inherit",
            fontWeight: 700, padding: "8px 20px", cursor: "pointer",
            boxShadow: `0 0 20px ${C.accentGlow}`,
          }}>
            Build it →
          </button>
        </div>
      </div>
    </div>
  );
}