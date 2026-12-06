"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ApiError, jsonBody, message, request, retryAfterDeadline } from "@/lib/api";
import type { Token, User } from "@/lib/contracts";

type SessionState = { status: "loading" | "anonymous" | "unavailable" | "ready"; user?: User };
type Admission = "financial" | "filing" | "report" | "login";
type Cooldowns = Partial<Record<Admission, number>>;
type Session = SessionState & {
  call: <T>(path: string, options?: RequestInit) => Promise<T>;
  stream: (path: string, options?: RequestInit) => Promise<Response>;
  restore: () => Promise<string | null>;
  signIn: (email: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
  deadlines: Cooldowns;
  canAdmit: (bucket: Admission) => boolean;
  limitAdmission: (bucket: Admission, error: unknown) => void;
};

const SessionContext = createContext<Session | null>(null);
const LockName = "finresearch-session";

async function withSessionLock<T>(action: () => Promise<T>): Promise<T> {
  return navigator.locks ? navigator.locks.request(LockName, async () => await action()) : action();
}

async function identity(access: string): Promise<User> {
  return (await request("/auth/me", { headers: { Authorization: `Bearer ${access}` } })).json();
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<SessionState>({ status: "loading" });
  const access = useRef<string | null>(null);
  const generation = useRef(0);
  const flight = useRef<{ generation: number; promise: Promise<string | null> } | null>(null);
  const channel = useRef<BroadcastChannel | null>(null);
  const cooldowns = useRef<Cooldowns>({});
  const [deadlines, setDeadlines] = useState<Cooldowns>({});

  const clearCooldowns = useCallback(() => {
    cooldowns.current = {};
    setDeadlines(cooldowns.current);
  }, []);
  const canAdmit = useCallback((bucket: Admission) => (cooldowns.current[bucket] ?? 0) <= Date.now(), []);
  const limitAdmission = useCallback((bucket: Admission, error: unknown) => {
    if (!(error instanceof ApiError) || error.status !== 429) return;
    const now = Date.now();
    const deadline = retryAfterDeadline(error.retryAfter, now) ?? now + 60_000;
    cooldowns.current = { ...cooldowns.current, [bucket]: Math.max(deadline, cooldowns.current[bucket] ?? 0) };
    setDeadlines(cooldowns.current);
  }, []);

  const restore = useCallback(() => {
    const version = generation.current;
    if (flight.current?.generation === version) return flight.current.promise;
    const promise = withSessionLock(async () => {
      if (generation.current !== version) return null;
      try {
        const token: Token = await (await request("/auth/refresh", { method: "POST" })).json();
        const user = await identity(token.access_token);
        if (generation.current !== version) return null;
        access.current = token.access_token;
        setState({ status: "ready", user });
        return token.access_token;
      } catch (error) {
        if (generation.current !== version) return null;
        access.current = null;
        const expired = error instanceof ApiError && error.status === 401;
        if (expired) clearCooldowns();
        setState({ status: expired ? "anonymous" : "unavailable" });
        return null;
      }
    }).finally(() => {
      if (flight.current?.promise === promise) flight.current = null;
    });
    flight.current = { generation: version, promise };
    return promise;
  }, [clearCooldowns]);

  useEffect(() => {
    const events = typeof BroadcastChannel === "function" ? new BroadcastChannel(LockName) : null;
    channel.current = events;
    if (events) events.onmessage = (event: MessageEvent<unknown>) => {
      if (event.data !== "login" && event.data !== "logout") return;
      generation.current++;
      access.current = null;
      clearCooldowns();
      setState({ status: event.data === "logout" ? "anonymous" : "loading" });
      if (event.data === "login") void restore();
    };
    void restore();
    return () => { events?.close(); channel.current = null; };
  }, [clearCooldowns, restore]);

  const signIn = useCallback(async (email: string, password: string) => {
    const version = ++generation.current;
    return withSessionLock(async () => {
      const token: Token = await (await request("/auth/login", jsonBody({ email, password }))).json();
      const user = await identity(token.access_token);
      if (generation.current !== version) return;
      clearCooldowns();
      access.current = token.access_token;
      setState({ status: "ready", user });
      channel.current?.postMessage("login");
    });
  }, [clearCooldowns]);

  const signOut = useCallback(async () => {
    generation.current++;
    access.current = null;
    clearCooldowns();
    setState({ status: "anonymous" });
    channel.current?.postMessage("logout");
    await withSessionLock(() => request("/auth/logout", { method: "POST" }));
  }, [clearCooldowns]);

  const stream = useCallback(async (path: string, options: RequestInit = {}) => {
    const version = generation.current;
    const send = async (token: string | null) => {
      if (generation.current !== version) throw new DOMException("Session changed", "AbortError");
      if (!token) throw new ApiError(401, null, null);
      const headers = new Headers(options.headers);
      headers.set("Authorization", `Bearer ${token}`);
      const response = await request(path, { ...options, headers });
      if (generation.current !== version) {
        await response.body?.cancel();
        throw new DOMException("Session changed", "AbortError");
      }
      return response;
    };
    const token = access.current;
    try {
      return await send(token);
    } catch (error) {
      if (generation.current !== version) throw new DOMException("Session changed", "AbortError");
      if (!(error instanceof ApiError) || error.status !== 401) throw error;
      options.signal?.throwIfAborted();
      const renewed = access.current !== token && access.current ? access.current : await restore();
      return send(renewed);
    }
  }, [restore]);

  const call = useCallback(async <T,>(path: string, options?: RequestInit): Promise<T> => {
    const response = await stream(path, options);
    return response.status === 204 ? undefined as T : response.json();
  }, [stream]);

  const value = useMemo(() => ({ ...state, call, stream, restore, signIn, signOut, deadlines, canAdmit, limitAdmission }),
    [state, call, stream, restore, signIn, signOut, deadlines, canAdmit, limitAdmission]);
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession() {
  const session = useContext(SessionContext);
  if (!session) throw new Error("Session provider is missing");
  return session;
}

export function useAdmission(bucket: Admission) {
  const { deadlines, canAdmit, limitAdmission } = useSession();
  const deadline = deadlines[bucket] ?? 0;
  const [, redraw] = useState(0);
  useEffect(() => {
    const remaining = deadline - Date.now();
    if (remaining <= 0) return;
    const timer = window.setInterval(() => {
      if (Date.now() >= deadline) {
        window.clearInterval(timer);
        redraw(value => value + 1);
      }
    }, Math.min(remaining, 1000));
    return () => window.clearInterval(timer);
  }, [deadline]);
  return {
    blocked: !canAdmit(bucket),
    time: new Date(deadline),
    allowed: () => canAdmit(bucket),
    record: (error: unknown) => limitAdmission(bucket, error),
  };
}

export function PrivateShell({ children }: { children: ReactNode }) {
  const { status, user, restore, signOut } = useSession();
  const pathname = usePathname();
  const router = useRouter();
  const [logoutError, setLogoutError] = useState(false);

  useEffect(() => {
    if (status === "anonymous" && !logoutError) router.replace(`/sign-in?next=${encodeURIComponent(pathname)}`);
  }, [status, router, pathname, logoutError]);

  async function endSession() {
    setLogoutError(true);
    try { await signOut(); setLogoutError(false); }
    catch { setLogoutError(true); }
  }

  if (logoutError && status === "anonymous") return <main className="page" id="main">
    <p role="alert">You signed out here. The server could not confirm sign-out.</p>
    <button className="button" onClick={endSession}>Retry sign-out</button>
  </main>;

  if (status === "unavailable") return <main className="page" id="main">
    <p role="alert">{message(new ApiError(503, null, null))}</p>
    <button className="button" onClick={() => void restore()}>Retry session</button>
  </main>;

  if (status !== "ready" || !user) return <main className="page" id="main"><p role="status">Checking your session…</p></main>;

  return <>
    <header className="masthead">
      <div className="masthead-inner">
        <Link href="/workspaces" className="wordmark"><span className="mark" aria-hidden="true">F</span> FinResearch</Link>
        <div className="account"><span title={user.email}>{user.email}</span><button className="button secondary" onClick={endSession}>Sign out</button></div>
      </div>
    </header>
    <main className="page" id="main" key={user.id}>{children}</main>
  </>;
}
