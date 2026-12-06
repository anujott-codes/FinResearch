"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { ApiError, internalReturn, jsonBody, request } from "@/lib/api";
import { useAdmission, useSession } from "./session";
import { Failure, Pending } from "./ui";

export function AuthForm({ registering }: { registering: boolean }) {
  const router = useRouter();
  const params = useSearchParams();
  const destination = internalReturn(params.get("next"));
  const { status, signIn } = useSession();
  const admission = useAdmission("login");
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const [registered, setRegistered] = useState(false);

  useEffect(() => {
    if (status === "ready") router.replace(destination);
  }, [destination, router, status]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !admission.allowed()) return;
    setError(undefined);
    setBusy(true);
    const form = new FormData(event.currentTarget);
    const email = String(form.get("email"));
    const password = String(form.get("password"));
    try {
      if (registering && !registered) {
        await request("/auth/register", jsonBody({ email, password }));
        setRegistered(true);
      }
      await signIn(email, password);
    } catch (error) { admission.record(error); setError(error); }
    finally { setBusy(false); }
  }

  return <main id="main" className="auth-page">
    <section className="auth-context">
      <div className="wordmark"><span aria-hidden="true" className="mark">F</span> FinResearch</div>
      <h1>Read the numbers.<br />Follow the filing.</h1>
      <p>Research Apple and Microsoft annual filings, trace figures to their sources, and save comparisons across FY2022–2024.</p>
      <div className="filing-index" aria-label="Available filing scope">
        <span>Annual filings</span><span>AAPL / MSFT</span>
        <span>Fiscal years</span><span>2022, 2023, 2024</span>
      </div>
    </section>
    <section className="auth-panel" aria-labelledby="auth-title">
      <h2 id="auth-title">{registering ? "Create an account" : "Sign in"}</h2>
      <form onSubmit={submit} className="form">
        <label>Email<input name="email" type="email" autoComplete="email" required /></label>
        <label>Password<input name="password" type="password" required minLength={registering ? 15 : 1} maxLength={128} autoComplete={registering ? "new-password" : "current-password"} />
          {registering && <span className="muted">Use at least 15 characters.</span>}</label>
        {error instanceof ApiError && error.status === 401 ? <p className="notice danger" role="alert">Check your email and password.</p>
          : error instanceof ApiError && error.status === 409 && registering ? <p className="notice danger" role="alert">This email already has an account. Sign in below.</p>
          : error ? <Failure error={error} /> : null}
        {admission.blocked && <Pending>Try signing in after {admission.time.toLocaleTimeString()}.</Pending>}
        <button className="button" disabled={busy || admission.blocked}>{busy ? "Please wait…" : registering && !registered ? "Create account" : "Sign in"}</button>
      </form>
      <p className="muted">{registering ? "Already have an account? " : "New to FinResearch? "}
        <Link href={`${registering ? "/sign-in" : "/register"}?next=${encodeURIComponent(destination)}`}>{registering ? "Sign in" : "Create an account"}</Link>
      </p>
    </section>
  </main>;
}
