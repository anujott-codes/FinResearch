import { PrivateShell } from "@/components/session";

export default function Layout({ children }: { children: React.ReactNode }) {
  return <PrivateShell>{children}</PrivateShell>;
}
