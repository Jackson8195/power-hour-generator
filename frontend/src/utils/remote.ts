import { useEffect, useRef, useState } from "react";

export type PlayerState = {
  render_id: number;
  title: string;
  time: number;
  duration: number;
  paused: boolean;
  volume: number;
  muted: boolean;
};

export type RemoteAction = "play" | "pause" | "seek" | "skip" | "volume" | "mute";
export type RemoteMessage =
  | ({ type: "state" } & PlayerState)
  | { type: "idle" }
  | { type: "command"; action: RemoteAction; value: number | null };

const RETRY_MS = 2000;

/** One end of the phone remote, reconnecting on its own (phones drop sockets when they sleep). */
export function useRemoteSocket(role: "player" | "remote", onMessage: (message: RemoteMessage) => void) {
  const socket = useRef<WebSocket | null>(null);
  const handler = useRef(onMessage);
  handler.current = onMessage;
  const [connected, setConnected] = useState(false);

  useEffect(() => {
    let closed = false;
    let timer = 0;
    function connect() {
      const scheme = window.location.protocol === "https:" ? "wss:" : "ws:";
      const ws = new WebSocket(`${scheme}//${window.location.host}/api/remote/ws?role=${role}`);
      socket.current = ws;
      ws.onopen = () => setConnected(true);
      ws.onmessage = (event) => handler.current(JSON.parse(event.data));
      ws.onclose = () => {
        if (closed) return;
        setConnected(false);
        timer = window.setTimeout(connect, RETRY_MS);
      };
    }
    // Deferred so StrictMode's mount-unmount-mount doesn't open a socket it drops at once.
    timer = window.setTimeout(connect, 0);
    return () => {
      closed = true;
      window.clearTimeout(timer);
      socket.current?.close();
    };
  }, [role]);

  function send(message: object) {
    if (socket.current?.readyState === WebSocket.OPEN) socket.current.send(JSON.stringify(message));
  }

  return { connected, send };
}
