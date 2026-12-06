import { RunView } from "@/components/runs";

export default async function Page({ params }: { params: Promise<{ runId: string }> }) {
  const { runId } = await params;
  return <RunView runId={runId} key={runId} />;
}
