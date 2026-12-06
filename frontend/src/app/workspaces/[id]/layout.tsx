import { WorkspaceShell } from "@/components/workspaces";

export default async function Layout({ children, params }: { children: React.ReactNode; params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <WorkspaceShell id={id} key={id}>{children}</WorkspaceShell>;
}
