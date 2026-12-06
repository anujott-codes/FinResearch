"use client";

import Link from "next/link";
import { ReportResults } from "./report-results";
import { useSavedReport } from "./runs";
import { Failure, Pending } from "./ui";
import { useWorkspace, workspacePath } from "./workspaces";

export function ReportPage({ id }: { id: string }) {
  const report = useSavedReport(id);
  const { workspace } = useWorkspace();
  return <>
    <Link href={`${workspacePath(workspace.id)}/history`} className="breadcrumb">Back to history</Link>
    {report.error ? <Failure error={report.error} retry={report.retry} />
      : report.value ? <ReportResults key={id} report={report.value} /> : <Pending>Loading saved report…</Pending>}
  </>;
}
