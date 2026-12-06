"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { ApiError, jsonBody } from "@/lib/api";
import type { Catalog, PendingDeletion, PendingDeletionList, Workspace, WorkspaceInput } from "@/lib/contracts";
import { useSession } from "./session";
import { dateLabel, Failure, Pending, Status, Table, useResource } from "./ui";

export const workspacePath = (id: string) => `/workspaces/${encodeURIComponent(id)}`;

function WorkspaceForm({ catalog, current, onSave, onCancel }: {
  catalog: Catalog; current?: Workspace; onSave: (value: WorkspaceInput) => Promise<void>; onCancel: () => void;
}) {
  const [error, setError] = useState<unknown>();
  const [invalid, setInvalid] = useState(false);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const companySet = new Set(data.getAll("companies"));
    const yearSet = new Set(data.getAll("years").map(Number));
    const companies = catalog.companies.filter(item => companySet.has(item.ticker))
      .map(item => item.ticker).filter((ticker): ticker is "AAPL" | "MSFT" => ticker === "AAPL" || ticker === "MSFT");
    const fiscal_years = catalog.fiscal_years.filter(year => yearSet.has(year));
    const name = String(data.get("name")).trim();
    if (!companies.length || !fiscal_years.length || !name) { setInvalid(true); return; }
    setInvalid(false);
    setError(undefined);
    setBusy(true);
    try { await onSave({ name, companies, fiscal_years }); }
    catch (error) { setError(error); }
    finally { setBusy(false); }
  }

  return <form className="form" onSubmit={submit}>
    <label>Workspace name<input autoFocus name="name" placeholder="Apple and Microsoft comparison" defaultValue={current?.name} required maxLength={120} /></label>
    <fieldset><legend>Companies</legend><div className="checks">{catalog.companies.map(company =>
      <label key={company.ticker}><input name="companies" type="checkbox" value={company.ticker} defaultChecked={current?.companies.includes(company.ticker)} />{company.name} <span className="muted">{company.ticker}</span></label>)}</div></fieldset>
    <fieldset><legend>Fiscal years</legend><div className="checks">{catalog.fiscal_years.map(year =>
      <label key={year}><input name="years" type="checkbox" value={year} defaultChecked={current?.fiscal_years.includes(year)} />{year}</label>)}</div></fieldset>
    {invalid && <p role="alert" className="notice danger">Enter a name and choose at least one company and fiscal year.</p>}
    {error ? <Failure error={error} /> : null}
    <div className="actions"><button className="button" disabled={busy}>{busy ? "Saving…" : current ? "Save changes" : "Create workspace"}</button>
      <button type="button" className="button secondary" onClick={onCancel} disabled={busy}>Cancel</button></div>
  </form>;
}

export function WorkspaceList() {
  const { call } = useSession();
  const router = useRouter();
  const [create, setCreate] = useState(false);
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const size = 20;
  const loadRows = useCallback((signal: AbortSignal) => call<{ items: Workspace[] }>(`/workspaces?limit=${size + 1}&offset=${offset}`, { signal }), [call, offset]);
  const loadCatalog = useCallback((signal: AbortSignal) => create ? call<Catalog | null>("/companies", { signal }) : Promise.resolve(null), [call, create]);
  const rows = useResource(loadRows, String(offset), revision);
  const catalog = useResource(loadCatalog, String(create), revision);

  return <>
    <div className="page-title">
      <div><h1>Workspaces</h1><p>Choose a workspace to review filings, ask questions, and open saved reports.</p></div>
      {!create && <button className="button" onClick={() => setCreate(true)}>Create workspace</button>}
    </div>
    {create && <section className="panel form-panel"><h2>Create workspace</h2>
      {catalog.error ? <Failure error={catalog.error} retry={() => setRevision(revision + 1)} /> : catalog.value
        ? <WorkspaceForm catalog={catalog.value} onCancel={() => setCreate(false)} onSave={async input => {
          const saved = await call<Workspace>("/workspaces", jsonBody(input));
          router.push(`${workspacePath(saved.id)}/documents`);
        }} /> : <Pending>Loading companies and fiscal years…</Pending>}
      {!catalog.value && <button className="button secondary" onClick={() => setCreate(false)}>Cancel</button>}
    </section>}
    {rows.error ? <Failure error={rows.error} retry={() => setRevision(revision + 1)} /> : !rows.value ? <Pending>Loading workspaces…</Pending>
      : rows.value.items.length ? <>
        <Table label="Your workspaces" headings={["Workspace", "Scope", "Readiness", "Updated"]}>
          {rows.value.items.slice(0, size).map(item => <tr key={item.id}>
            <th scope="row"><Link href={`${workspacePath(item.id)}/research`}>{item.name}</Link></th>
            <td>{item.companies.join(", ")}<span className="cell-sub">FY {item.fiscal_years.join(", ")}</span></td>
            <td><Status value={item.status} /></td><td>{dateLabel(item.updated_at)}</td>
          </tr>)}
        </Table>
        <Pagination offset={offset} size={size} more={rows.value.items.length > size} change={setOffset} />
      </> : <div className="empty"><h2>No workspaces yet</h2><p>Create a workspace to select companies and fiscal years.</p></div>}
    <PendingDeletions />
  </>;
}

function PendingDeletions() {
  const { call } = useSession();
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState<string>();
  const [error, setError] = useState<unknown>();
  const size = 20;
  const load = useCallback((signal: AbortSignal) => call<PendingDeletionList>(
    `/workspaces/deletions?limit=${size + 1}&offset=${offset}`, { signal }
  ), [call, offset]);
  const rows = useResource(load, String(offset), revision);
  const retry = () => setRevision(value => value + 1);

  async function cleanup(id: string) {
    if (busy) return;
    setBusy(id);
    setError(undefined);
    try {
      await call(workspacePath(id), { method: "DELETE" });
    } catch (error) {
      if (!isNotFound(error)) setError(error);
    } finally {
      setBusy(undefined);
      retry();
    }
  }

  if (rows.error) return <Failure error={rows.error} retry={retry} />;
  if (!rows.value || (!rows.value.items.length && !offset && !error)) return null;
  return <section aria-labelledby="pending-deletions-title" className="panel">
    <h2 id="pending-deletions-title">Pending deletions</h2>
    <p>These workspaces are unavailable while cleanup is pending.</p>
    {error ? <Failure error={error} /> : null}
    <Table label="Pending workspace deletions" headings={["Workspace", "Started", "Cleanup"]}>
      {rows.value.items.slice(0, size).map(item => <tr key={item.id}>
        <th scope="row"><Link href={workspacePath(item.id)}>{item.name}</Link></th>
        <td>{dateLabel(item.deletion_started_at)}</td>
        <td><button className="button secondary" disabled={!!busy} onClick={() => void cleanup(item.id)}>
          {busy === item.id ? "Cleaning up…" : "Retry cleanup"}
        </button></td>
      </tr>)}
    </Table>
    <Pagination offset={offset} size={size} more={rows.value.items.length > size} change={setOffset} />
  </section>;
}

function isNotFound(error: unknown) {
  return error instanceof ApiError && error.status === 404;
}

type WorkspaceAccess = { state: "active"; workspace: Workspace } | { state: "deleting"; deletion: PendingDeletion };

export function Pagination({ offset, size, more, change }: { offset: number; size: number; more: boolean; change: (offset: number) => void }) {
  if (!offset && !more) return null;
  return <nav aria-label="Pagination" className="actions pagination">
    <button className="button secondary" disabled={!offset} onClick={() => change(offset - size)}>Previous</button>
    <span>Page {Math.floor(offset / size) + 1}</span>
    <button className="button secondary" disabled={!more} onClick={() => change(offset + size)}>Next</button>
  </nav>;
}

const WorkspaceContext = createContext<{ workspace: Workspace; refresh: () => void } | null>(null);

export function useWorkspace() {
  const context = useContext(WorkspaceContext);
  if (!context) throw new Error("Workspace context is missing");
  return context;
}

export function WorkspaceShell({ id, children }: { id: string; children: ReactNode }) {
  const { call } = useSession();
  const pathname = usePathname();
  const router = useRouter();
  const [revision, setRevision] = useState(0);
  const [override, setOverride] = useState<WorkspaceAccess>();
  const [settings, setSettings] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<unknown>();
  const refreshVersion = useRef(0);
  const mutation = useRef(false);
  const root = workspacePath(id);
  const load = useCallback(async (signal?: AbortSignal): Promise<WorkspaceAccess> => {
    try {
      return { state: "active", workspace: await call<Workspace>(root, { signal }) };
    } catch (error) {
      if (!isNotFound(error)) throw error;
      return { state: "deleting", deletion: await call<PendingDeletion>(`${root}/deletion`, { signal }) };
    }
  }, [call, root]);
  const resource = useResource(load, id, revision);
  const retry = () => { refreshVersion.current++; setOverride(undefined); setRevision(old => old + 1); };
  const refresh = useCallback(() => {
    if (mutation.current) return;
    const version = ++refreshVersion.current;
    void load().then(value => {
      if (version === refreshVersion.current) setOverride(value);
    }, error => {
      if (version === refreshVersion.current && isNotFound(error)) {
        setOverride(undefined);
        setRevision(value => value + 1);
      }
    });
  }, [load]);

  async function remove() {
    if (mutation.current) return;
    mutation.current = true;
    refreshVersion.current++;
    setDeleting(true);
    setDeleteError(undefined);
    setSettings(false);
    try {
      await call(root, { method: "DELETE" });
      router.replace("/workspaces");
    } catch (error) {
      setDeleteError(error);
      retry();
      setDeleting(false);
      mutation.current = false;
    }
  }

  const access = override ?? resource.value;
  const trail = [["research", "Research"], ["documents", "Documents"], ["history", "History"]] as const;
  if (deleting) return <Pending>Cleaning up workspace…</Pending>;
  if (resource.error && !override) return <>
    <Link href="/workspaces">All workspaces</Link>
    <Failure error={resource.error} retry={retry} />
  </>;
  if (!access) return <Pending>Checking workspace status…</Pending>;
  if (access.state === "deleting") return <section className="panel">
    <Link href="/workspaces">All workspaces</Link>
    <h1>Deletion pending</h1>
    <p>{access.deletion.name} is unavailable while cleanup is pending.</p>
    {deleteError ? <Failure error={deleteError} /> : null}
    <button className="button secondary" autoFocus onClick={() => void remove()}>Retry cleanup</button>
  </section>;
  const workspace = access.workspace;

  return <WorkspaceContext.Provider value={{ workspace, refresh }}>
    <Link href="/workspaces" className="breadcrumb">All workspaces</Link>
    <div className="page-title workspace-title">
      <div><h1>{workspace.name}</h1>
        <p>{workspace.companies.join(" / ")} <span className="separator">|</span> FY {workspace.fiscal_years.join(", ")} <Status value={workspace.status} /></p>
      </div>
      <button className="button secondary" onClick={() => setSettings(value => !value)} aria-expanded={settings}>Workspace settings</button>
    </div>
    <nav className="workspace-nav" aria-label="Workspace">{trail.map(([route, label]) =>
      <Link key={route} href={`${root}/${route}`} aria-current={pathname === `${root}/${route}` || route === "history" && /\/(runs|reports)\//.test(pathname) ? "page" : undefined}>{label}</Link>)}</nav>
    {deleteError ? <Failure error={deleteError} /> : null}
    {settings && <WorkspaceSettings workspace={workspace} close={() => setSettings(false)} remove={remove}
      saved={value => { refreshVersion.current++; setOverride({ state: "active", workspace: value }); }} />}
    <div key={`${workspace.companies.join(",")}:${workspace.fiscal_years.join(",")}`}>{children}</div>
  </WorkspaceContext.Provider>;
}

function WorkspaceSettings({ workspace, close, saved, remove }: {
  workspace: Workspace; close: () => void; saved: (value: Workspace) => void; remove: () => Promise<void>;
}) {
  const { call } = useSession();
  const dialog = useRef<HTMLDialogElement>(null);
  const label = useId();
  const load = useCallback((signal: AbortSignal) => call<Catalog>("/companies", { signal }), [call]);
  const catalog = useResource(load, workspace.id);
  return <section className="panel form-panel"><h2>Workspace settings</h2>
    {catalog.error ? <Failure error={catalog.error} /> : catalog.value
      ? <WorkspaceForm catalog={catalog.value} current={workspace} onCancel={close} onSave={async input => {
        saved(await call(workspacePath(workspace.id), jsonBody(input, "PATCH")));
        close();
      }} /> : <Pending />}
    <button className="button destructive" onClick={() => dialog.current?.showModal()}>Delete workspace</button>
    <dialog ref={dialog} aria-labelledby={label}>
      <h2 id={label}>Delete this workspace?</h2>
      <p>This removes the workspace, its documents, and its saved reports.</p>
      <form className="actions" onSubmit={event => { event.preventDefault(); void remove(); }}>
        <button className="button secondary" type="button" onClick={() => dialog.current?.close()}>Cancel</button>
        <button className="button destructive">Delete workspace</button>
      </form>
    </dialog>
  </section>;
}
