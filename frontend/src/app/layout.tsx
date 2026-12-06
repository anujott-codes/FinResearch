import type { Metadata } from "next";
import "@fontsource-variable/newsreader";
import "@fontsource-variable/source-sans-3";
import "./styles.css";
import { SessionProvider } from "@/components/session";

export const metadata: Metadata = {
  title: "FinResearch",
  description: "Research annual filings with figures, evidence, and saved comparisons.",
};

export default function Layout({ children }: { children: React.ReactNode }) {
  return <html lang="en"><body>
    <a href="#main" className="skip-link">Skip to content</a>
    <SessionProvider>{children}</SessionProvider>
  </body></html>;
}
