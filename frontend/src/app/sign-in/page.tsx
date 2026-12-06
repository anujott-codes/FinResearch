import { Suspense } from "react";
import { AuthForm } from "@/components/auth-form";

export default function Page() {
  return <Suspense fallback={<main id="main" className="page">Loading sign-in…</main>}><AuthForm registering={false} /></Suspense>;
}
