import { useCallback, useEffect, useRef, useState } from "react";
import { errorMessage, request } from "./api";
import type { Snapshot } from "./types";

// The session view is keyed by session ID. Its stream, cursor and transient UI
// are discarded together; reconnects always start from a recorded sequence.
export function useRecord(base: string, refreshProject: () => Promise<void>) {
  const [record, setRecord] = useState<Snapshot | null>(null);
  const [connection, setConnection] = useState("");
  const [progress, setProgress] = useState("");
  const [error, setError] = useState("");
  const serial = useRef(0);
  const windowSize=useRef(30);
  const refresh = useCallback(async () => {
    const id = ++serial.current;
    const data = await request<Snapshot>(base+"?turn_limit="+windowSize.current);
    if (id === serial.current) { setRecord(data); setError(""); }
    return data;
  }, [base]);

  useEffect(() => {
    if (!base) return;
    let stream: EventSource | undefined;
    let timer: ReturnType<typeof setTimeout>;
    let generation = 0;
    function disconnect() {
      ++generation;
      ++serial.current;
      clearTimeout(timer);
      stream?.close();
    }
    async function connect() {
      disconnect();
      const version = generation;
      setConnection("Connecting…"); setProgress("");
      try {
        const snapshot = await refresh();
        if (version !== generation) return;
        const params = new URLSearchParams({after:String(snapshot.last_seq)});
        if (snapshot.project_seq !== undefined) params.set("project_after",String(snapshot.project_seq));
        stream = new EventSource(base + "/events?" + params);
        stream.onopen = () => setConnection("Connected");
        stream.onerror = () => setConnection("Reconnecting…");
        stream.addEventListener("change", event => {
          if (event.data === '"project_record_changed"') {
            void refreshProject().catch(e => setError(errorMessage(e)));
          }
          clearTimeout(timer);
          timer = setTimeout(() => refresh().catch(e => setError(errorMessage(e))), 100);
        });
        stream.addEventListener("progress", event => {
          const frame = JSON.parse(event.data);
          setProgress(frame ? "Generating · " + frame[1].toLocaleString() + " characters" : "");
        });
      } catch (e) { if (version === generation) setError(errorMessage(e)); }
    }
    function restore(event: PageTransitionEvent) { if (event.persisted) void connect(); }
    void connect();
    window.addEventListener("pagehide", disconnect);
    window.addEventListener("pageshow", restore);
    return () => {
      disconnect();
      window.removeEventListener("pagehide", disconnect);
      window.removeEventListener("pageshow", restore);
    };
  }, [base, refresh, refreshProject]);
  const full = useCallback(async () => {
    windowSize.current=Number.MAX_SAFE_INTEGER;
    await refresh();
  }, [refresh]);
  async function earlier() {windowSize.current+=30;await refresh();}
  return {record, refresh, earlier, full, progress, connection, error};
}
