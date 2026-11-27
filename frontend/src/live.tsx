// One shared Server-Sent Events connection for the whole app.
// Components subscribe to event types and refetch when relevant updates arrive.
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { streamUrl } from "./api";
import { useAuth } from "./auth";
import type { LiveMessage } from "./types";

type Listener = (m: LiveMessage) => void;

interface LiveCtx {
  connected: boolean;
  last: LiveMessage | null;
  subscribe: (fn: Listener) => () => void;
}

const Ctx = createContext<LiveCtx>({ connected: false, last: null, subscribe: () => () => {} });

export function LiveProvider({ children }: { children: ReactNode }) {
  const [connected, setConnected] = useState(false);
  const [last, setLast] = useState<LiveMessage | null>(null);
  const listeners = useRef(new Set<Listener>());
  const { user } = useAuth();
  const who = user ? `${user.kind}:${user.staff_id ?? user.passenger_id ?? user.name}` : null;

  useEffect(() => {
    if (!who) { setConnected(false); return; }   // the stream needs a session
    // EventSource reconnects automatically and resends Last-Event-ID. After a gap (network blip, backend
    // restart) screens are also told to refetch, so nothing missed while disconnected stays stale.
    const es = new EventSource(streamUrl);
    let dropped = false;
    es.onopen = () => {
      setConnected(true);
      if (dropped) {
        const msg = { seq: -1, at: new Date().toISOString(), type: "live.reconnected", data: {} } as LiveMessage;
        listeners.current.forEach((l) => l(msg));
      }
      dropped = false;
    };
    es.onerror = () => { setConnected(false); dropped = true; };
    const handle = (e: MessageEvent) => {
      try {
        const msg = JSON.parse(e.data) as LiveMessage;
        if (msg.type === "system.reset") {
          // Every open tab starts from the clean ops day. Incident pages no longer exist: go to the board.
          if (window.location.pathname.startsWith("/admin/incidents")) window.location.assign("/admin");
          else window.location.reload();
          return;
        }
        setLast(msg);
        listeners.current.forEach((l) => l(msg));
      } catch { /* ignore malformed frames */ }
    };
    const types = [
      "feed.event", "incident.detected", "incident.watch", "incident.state", "incident.corroborated",
      "incident.replan", "incident.escalated", "incident.asset_restored", "plan.proposed", "plan.executed",
      "plan.enriched",
      "work_order.created", "work_order.updated", "task.sent", "task.updated", "task.escalated",
      "notifications.sent", "offer.accepted", "error", "system.reset",
    ];
    types.forEach((t) => es.addEventListener(t, handle as EventListener));
    return () => es.close();
  }, [who]);

  const subscribe = useCallback((fn: Listener) => {
    listeners.current.add(fn);
    return () => { listeners.current.delete(fn); };
  }, []);

  return <Ctx.Provider value={{ connected, last, subscribe }}>{children}</Ctx.Provider>;
}

export const useLive = () => useContext(Ctx);

/** Call `fn` for each live message whose type matches (prefix match, e.g. "task."). */
export function useLiveEvent(prefixes: string[], fn: Listener) {
  const { subscribe } = useLive();
  const ref = useRef(fn);
  ref.current = fn;
  const key = JSON.stringify(prefixes);
  useEffect(() => {
    const ps: string[] = JSON.parse(key);
    if (!ps.length) return;            // no prefixes = not interested (an empty list used to match everything)
    return subscribe((m) => { if (ps.some((p) => m.type.startsWith(p))) ref.current(m); });
  }, [subscribe, key]);
}

/**
 * Fetch data and keep it fresh: refetches (debounced) whenever a matching live event arrives.
 * Keeps showing the previous data while reloading, so screens never flicker.
 */
export function useResource<T>(fetcher: () => Promise<T>, deps: unknown[], refreshOn: string[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const timer = useRef<number | undefined>(undefined);
  const fetchRef = useRef(fetcher);
  fetchRef.current = fetcher;
  const seq = useRef(0);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const d = await fetchRef.current();
      if (mine === seq.current) { setData(d); setError(null); }
    } catch (e) {
      if (mine === seq.current) setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (mine === seq.current) setLoading(false);
    }
  }, []);

  useEffect(() => { setLoading(true); load(); }, deps); // eslint-disable-line react-hooks/exhaustive-deps

  useLiveEvent(refreshOn.length ? [...refreshOn, "live.reconnected"] : [], () => {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(load, 250);
  });

  return { data, error, loading, reload: load, setData };
}
