// src/hooks/useWebSocket.js
import { useEffect, useRef, useCallback } from "react";

export function useWebSocket(sessionId, onMessage) {
  const ws          = useRef(null);
  const onMsgRef    = useRef(onMessage);
  onMsgRef.current  = onMessage;

  const connect = useCallback(() => {
    if (!sessionId) return;
    if (ws.current) {
      ws.current.close();
      ws.current = null;
    }

    // Use Vite proxy path — works in dev and production
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url   = `${proto}//${window.location.host}/ws/${sessionId}`;

    console.log("[ws] Connecting:", url);
    const socket = new WebSocket(url);

    socket.onopen = () => console.log("[ws] Connected:", sessionId);

    socket.onmessage = (e) => {
      try {
        const data = JSON.parse(e.data);
        if (data.type !== "ping") onMsgRef.current(data);
      } catch (err) {
        console.error("[ws] Parse error:", err);
      }
    };

    socket.onerror = (err) => console.error("[ws] Error:", err);

    socket.onclose = (e) => {
      console.log("[ws] Closed:", e.code);
      ws.current = null;
    };

    ws.current = socket;
  }, [sessionId]);

  useEffect(() => {
    connect();
    return () => {
      if (ws.current) {
        ws.current.close();
        ws.current = null;
      }
    };
  }, [connect]);
}