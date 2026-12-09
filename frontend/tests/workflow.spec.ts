import { execFileSync } from "node:child_process";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

const password = "fixture-example-password";
const repository = path.resolve(process.cwd(), "..");
const compose = [
  "compose", "--project-name", process.env.M7_COMPOSE_PROJECT || "finresearch-m7", "--env-file", ".env.demo.example",
  "-f", "docker-compose.yml", "-f", "compose.demo.yml", "--profile", "ingestion", "--profile", "storage",
];
const fixtureControl = "/tmp/finresearch-demo-control";

function workerControl(operation: "hold" | "status" | "release", worker: "research" | "ingestion" = "research") {
  const file = worker === "research" ? fixtureControl : "/tmp/finresearch-demo-ingestion-control";
  const args = operation === "hold" ? ["touch", file]
    : operation === "status" ? ["cat", file] : ["rm", "-f", file];
  return execFileSync("docker", [...compose, "exec", "-T", worker, ...args], { cwd: repository, encoding: "utf8" }).trim();
}

async function register(page: Page, type: string) {
  await page.goto("/register");
  await page.getByLabel("Email").fill(`${type}-${crypto.randomUUID()}@example.com`);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page).toHaveURL(/\/workspaces$/);
}

async function createWorkspace(page: Page, name: string) {
  await page.getByRole("button", { name: "Create workspace" }).click();
  await page.getByLabel("Workspace name").fill(name);
  await page.getByLabel("Apple", { exact: false }).check();
  await page.getByLabel("Microsoft", { exact: false }).check();
  for (const year of [2022, 2023, 2024]) await page.getByLabel(String(year), { exact: true }).check();
  await page.getByRole("button", { name: "Create workspace" }).click();
  await expect(page).toHaveURL(/\/documents$/);
  return page.url().replace(/\/documents$/, "");
}

test("authentication, filings, figures and a durable comparative report", async ({ page, context, browser }, info) => {
  await register(page, "owner");
  const base = await createWorkspace(page, "Apple and Microsoft comparison");

  await page.getByLabel("PDF file", { exact: false }).setInputFiles({
    name: "invalid.pdf", mimeType: "application/pdf", buffer: Buffer.from("invalid"),
  });
  await page.getByRole("button", { name: "Upload PDF" }).click();
  await expect(page.locator("main").getByRole("alert")).toContainText("valid PDF");
  await page.getByLabel("PDF file", { exact: false }).setInputFiles({
    name: "research-notes.pdf", mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"),
  });
  await page.getByRole("button", { name: "Upload PDF" }).click();
  await expect(page.getByText("research-notes.pdf")).toBeVisible();
  await page.getByRole("checkbox", { name: /Select research-notes.pdf/ }).check();
  await expect(page.getByRole("button", { name: "Index selected PDFs" })).toBeDisabled();

  const documentTable = page.getByRole("region", { name: "Workspace documents" });
  const holdIngestion = process.env.M7_WORKER_CONTROL === "1";
  if (holdIngestion) workerControl("hold", "ingestion");
  try {
    await page.getByRole("button", { name: "Import SEC filings" }).click();
    if (holdIngestion) {
      await expect.poll(() => workerControl("status", "ingestion")).toBe("held");
      await expect(documentTable.getByText("Processing", { exact: true })).toHaveCount(1);
      await expect(documentTable.getByText("Queued", { exact: true })).toHaveCount(5);
      await page.reload();
      await expect(documentTable.getByText("Processing", { exact: true })).toHaveCount(1);
      await expect(documentTable.getByText("Queued", { exact: true })).toHaveCount(5);
    }
  } finally {
    if (holdIngestion) workerControl("release", "ingestion");
  }
  await expect(page.getByText("Succeeded", { exact: true })).toHaveCount(6, { timeout: 90_000 });
  await expect(documentTable.getByText("Indexed", { exact: true })).toHaveCount(6);
  await expect(documentTable).toContainText("MSFT FY2024 10-K");

  const second = await context.newPage();
  await Promise.all([page.reload(), second.goto(`${base}/research`)]);
  await expect(page.getByRole("heading", { name: "Apple and Microsoft comparison" })).toBeVisible();
  await expect(second.getByRole("heading", { name: "Apple and Microsoft comparison" })).toBeVisible();
  await second.close();

  await page.getByRole("link", { name: "Research", exact: true }).click();
  await page.getByLabel("Research question").fill("What was Apple's revenue in FY2024?");
  await page.getByRole("button", { name: "Ask financial question" }).click();
  await expect(page.getByRole("region", { name: "Exact financial values" })).toContainText("391,035,000,000");
  await page.getByRole("button", { name: "Inspect source 1" }).click();
  await expect(page.getByRole("complementary")).toContainText("AAPL FY2024");
  await page.getByRole("button", { name: "Back to result" }).click();
  await expect(page.getByRole("button", { name: "Inspect source 1" })).toBeFocused();

  await page.getByLabel("Research question").fill("Calculate Microsoft's FY2024 revenue growth.");
  await page.getByRole("button", { name: "Ask financial question" }).click();
  await expect(page.getByRole("region", { name: "Exact financial values" })).toContainText("Year-over-year revenue growth");
  await page.getByRole("radio", { name: "Filing Q&A" }).check();
  await page.getByLabel("Research question").fill("What were Microsoft's key business risks in FY2024?");
  await page.getByRole("button", { name: "Ask about filings" }).click();
  await expect(page.getByRole("heading", { name: "Filing answer" })).toBeVisible({ timeout: 40_000 });
  await expect(page.getByText(/Synthetic FY2024 fixture risk:/)).toBeVisible();
  await page.getByRole("button", { name: "Inspect source 1" }).first().click();
  await expect(page.getByRole("link", { name: "Open SEC filing", exact: false })).toBeVisible();

  await expect(page.getByRole("complementary")).toContainText("MSFT FY2024 10-K");
  await page.route("**/api/v1/workspaces/*/query", route => route.fulfill({
    contentType: "text/event-stream",
    body: 'event: progress\ndata: {"stage":"retrieving"}\n\n',
  }), { times: 1 });
  await page.getByRole("button", { name: "Ask about filings" }).click();
  await expect(page.getByRole("button", { name: "Retry without live updates" })).toBeVisible();
  await page.getByRole("button", { name: "Retry without live updates" }).click();
  await expect(page.getByText(/Synthetic FY2024 fixture risk:/)).toBeVisible();

  await page.getByRole("radio", { name: "Comparative report" }).check();
  for (const [question, unsupported] of [
    ["Compare Apple and Microsoft's EPS and major business risks in FY2024.", "EPS"],
    ["Compare Apple and Tesla's financial performance in FY2024.", "Tesla"],
  ]) {
    await page.getByLabel("Research question").fill(question);
    await page.getByRole("button", { name: "Generate report" }).click();
    await expect(page.locator("main").getByRole("alert")).toContainText(unsupported);
    await expect(page.getByLabel("Research question")).toHaveValue(question);
    await expect(page).toHaveURL(/\/research$/);
  }

  const useHold = process.env.M7_WORKER_CONTROL === "1";
  if (useHold) workerControl("hold");
  try {
    await page.getByRole("radio", { name: "Comparative report" }).check();
    await page.getByLabel("Research question").fill(
      "Generate a comparative financial research report for Apple and Microsoft from FY2022 to FY2024, covering revenue, net income, profitability, and growth trends.",
    );
    // Admit the first request normally and simulate a lost response in the browser.
    let originalKey: string | undefined;
    await page.route("**/api/v1/workspaces/*/research", async route => {
      if (route.request().method() !== "POST") return route.continue();
      originalKey = route.request().headers()["idempotency-key"];
      const response = await route.fetch({ maxRetries: 0 });
      expect(response.status()).toBe(202);
      await route.abort("failed");
    }, { times: 1 });
    await page.getByRole("button", { name: "Generate report" }).click();
    await page.clock.install();
    await page.route("**/api/v1/workspaces/*/research", async route => {
      expect(route.request().headers()["idempotency-key"]).toBe(originalKey);
      await route.fulfill({ status: 429, headers: { "Retry-After": "5" }, json: { detail: { code: "rate_limited" } } });
    }, { times: 1 });
    const recovery = page.getByRole("button", { name: "Recover submission" });
    await recovery.click();
    await expect(recovery).toBeDisabled();
    await expect(page.getByText("Too many requests.", { exact: false })).toBeVisible();
    await page.clock.fastForward(6000);
    await expect(recovery).toBeEnabled();
    const replay = page.waitForRequest(request => request.method() === "POST" && request.url().endsWith("/research"));
    await recovery.click();
    expect((await replay).headers()["idempotency-key"]).toBe(originalKey);
    await expect(page).toHaveURL(/\/runs\/[^/]+$/);
    const runUrl = page.url();
    if (useHold) await expect.poll(() => workerControl("status"), { timeout: 25_000 }).toBe("held");
    await page.goto("about:blank");
    if (useHold) {
      workerControl("release");
      await expect.poll(async () => {
        const token = await context.request.post(new URL("/api/v1/auth/refresh", base).href, {
          headers: { Origin: new URL(base).origin },
        });
        if (!token.ok()) return token.status();
        const response = await context.request.get(new URL(`/api/v1/research/${runUrl.split("/").at(-1)}`, base).href, {
          headers: { Authorization: `Bearer ${(await token.json()).access_token}` },
        });
        return response.ok() ? (await response.json()).status : response.status();
      }, { timeout: 45_000, intervals: [1800, 3000] }).toBe("completed");
    }
    await page.goto(runUrl);
    await page.getByRole("link", { name: "Open report" }).click({ timeout: 70_000 });
    const reportUrl = page.url();
    await expect(page.getByRole("heading", { name: "AAPL and MSFT · FY2022–FY2024" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Executive summary" })).toBeVisible();
    await expect(page.getByRole("figure", { name: "Revenue trend line chart", exact: true })).toBeVisible();
    await expect(page.getByRole("figure", { name: "Revenue trend line chart", exact: true }).locator("canvas"))
      .toHaveJSProperty("width", 330);
    await expect(page.getByRole("region", { name: "Exact financial values" })).toContainText("Revenue");
    await page.getByRole("button", { name: "Inspect source 1" }).first().click();
    await expect(page.getByRole("link", { name: "Open SEC filing", exact: false })).toBeVisible();

    for (const width of [1280, 375]) {
      await page.setViewportSize({ width, height: 900 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      const region = page.getByRole("region", { name: "Exact financial values" });
      if (width === 375) {
        expect(await region.evaluate(element => element.scrollWidth > element.clientWidth)).toBe(true);
      }
      if (process.env.M7_SCREENSHOTS === "1") {
        await page.evaluate(() => scrollTo(0, 0));
        await page.screenshot({ path: info.outputPath(`report-${width}.png`) });
      }
    }

    await page.getByRole("link", { name: "History", exact: true }).click();
    await expect(page.getByRole("link", { name: "Open report" })).toHaveCount(1);
    await page.getByRole("link", { name: "Open report" }).click();
    await expect(page.getByRole("heading", { name: "Multi-year trends" })).toBeVisible();

    for (const risks of [false, true]) {
      await page.goto(`${base}/research`);
      await page.getByRole("radio", { name: "Comparative report" }).check();
      await page.getByLabel("Research question").fill(risks
        ? "Compare the major business risks and financial performance of Apple and Microsoft in FY2024."
        : "Compare Apple and Microsoft's financial performance in FY2024.");
      await page.getByRole("button", { name: "Generate report" }).click();
      await page.getByRole("link", { name: "Open report" }).click({ timeout: 45_000 });
      await expect(page.getByRole("figure", { name: "Revenue comparison bar chart", exact: true })).toBeVisible();
      await expect(page.getByRole("region", { name: "Exact financial values" })).toContainText("245,122,000,000");
      if (risks) {
        await expect(page.getByRole("heading", { name: "Business risks" })).toBeVisible();
        await expect(page.getByText(/company discloses potential operational interruptions/)).toHaveCount(2);
      }
    }
    await page.getByRole("link", { name: "History", exact: true }).click();
    await expect(page.getByRole("link", { name: "Open report" })).toHaveCount(3);
    const stranger = await browser.newContext();
    const foreign = await stranger.newPage();
    await register(foreign, "foreign");
    await foreign.goto(reportUrl);
    await expect(foreign.locator("main").getByRole("alert")).toContainText("unavailable");
    await stranger.close();

    await page.getByRole("button", { name: "Workspace settings" }).click();
    await page.getByLabel("Microsoft", { exact: false }).uncheck();
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByRole("button", { name: "Workspace settings" })).toHaveAttribute("aria-expanded", "false");
    await page.getByRole("button", { name: "Refresh history" }).click();
    await expect(page.getByRole("link", { name: "Open report" })).toHaveCount(0);
    await page.goto(reportUrl);
    await expect(page.locator("main").getByRole("alert")).toContainText("unavailable");

    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page).toHaveURL(/\/sign-in\?/);
    await page.reload();
    await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  } finally {
    if (useHold) workerControl("release");
  }
});

test("private PDF indexing, cited answer, and deletion", async ({ page }) => {
  test.skip(process.env.M7_PRIVATE_PDF !== "1", "Use the fixture stack with both private PDF flags enabled.");
  await register(page, "pdf-owner");
  const base = await createWorkspace(page, "Private PDF lifecycle");
  const textPDF = execFileSync("docker", [...compose, "exec", "-T", "api", "python", "-c",
    "import sys; from m3_support import text_pdf; sys.stdout.buffer.write(text_pdf())"], { cwd: repository });
  const table = page.getByRole("region", { name: "Workspace documents" });
  async function uploadAndIndex(name: string, buffer: Buffer) {
    await page.getByLabel("PDF file", { exact: false }).setInputFiles({ name, mimeType: "application/pdf", buffer });
    await page.getByRole("button", { name: "Upload PDF" }).click();
    await table.getByRole("checkbox", { name: `Select ${name} for hosted ingestion` }).check();
    await page.getByRole("checkbox", { name: /Allow hosted processing/ }).check();
    await page.getByRole("button", { name: "Index selected PDFs" }).click();
  }

  await uploadAndIndex("fixture-notes.pdf", textPDF);
  const row = table.getByRole("row", { name: /fixture-notes.pdf/ });
  await expect(row.getByText("Indexed", { exact: true })).toBeVisible({ timeout: 40_000 });
  await uploadAndIndex("unreadable.pdf", Buffer.from("%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"));
  const failed = table.getByRole("row", { name: /unreadable.pdf/ });
  await expect(failed.getByText("Failed", { exact: true })).toBeVisible();
  await expect(failed).toContainText("Upload an unlocked, readable copy");

  async function ask() {
    await page.goto(`${base}/research`);
    await page.getByRole("radio", { name: "Filing Q&A" }).check();
    await page.getByRole("checkbox", { name: "Search uploaded PDFs only" }).check();
    await page.getByLabel("Research question").fill("What text is on the first page of the PDF?");
    await page.getByRole("button", { name: "Ask about filings" }).click();
    await expect(page.getByRole("heading", { name: "PDF answer" })).toBeVisible();
  }
  await ask();
  await expect(page.getByText(/Private PDF fixture text on page one/)).toBeVisible();
  await page.getByRole("button", { name: "Inspect source 1" }).click();
  await expect(page.getByRole("complementary")).toContainText("fixture-notes.pdf");
  await expect(page.getByRole("complementary")).toContainText("Page 1");

  await page.getByRole("link", { name: "Documents", exact: true }).click();
  await row.getByRole("button", { name: "Delete fixture-notes.pdf" }).click();
  await page.getByRole("dialog", { name: "Delete fixture-notes.pdf?" }).getByRole("button", { name: "Cancel" }).click();
  await expect(row).toBeVisible();
  await row.getByRole("button", { name: "Delete fixture-notes.pdf" }).click();
  await page.getByRole("dialog", { name: "Delete fixture-notes.pdf?" }).getByRole("button", { name: "Delete PDF" }).click();
  await expect(row).toHaveCount(0);
  await ask();
  await expect(page.getByText(/indexed PDFs did not provide enough evidence/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Inspect source 1" })).toHaveCount(0);
});

test("financial admission enforces a cooldown independent of the filing quota", async ({ page }) => {
  await register(page, "cooldown");
  await createWorkspace(page, "Cooldown verification");
  await page.getByRole("link", { name: "Research", exact: true }).click();
  const time = Date.now();
  await page.clock.install({ time });
  await page.clock.pauseAt(time + 1000);
  await page.getByLabel("Research question").fill("What was Apple's revenue in FY2024?");
  let financial = 0;
  let filing = 0;
  await page.route("**/api/v1/workspaces/*/query", async route => {
    if (route.request().postDataJSON().workflow !== "research") {
      filing++;
      return route.abort("failed");
    }
    financial++;
    await route.fulfill({ status: 429, headers: financial === 1 ? { "Retry-After": "60" } : {} });
  });
  const submit = page.getByRole("button", { name: "Ask financial question" });
  await submit.click();
  await expect(page.getByText("Too many requests.", { exact: false })).toBeVisible();
  await expect(submit).toBeDisabled();
  await page.getByLabel("Research question").press("Enter");
  await page.locator("form.composer").evaluate((form: HTMLFormElement) => form.requestSubmit());
  expect(financial).toBe(1);
  await page.getByRole("radio", { name: "Filing Q&A" }).check();
  await page.getByRole("button", { name: "Ask about filings" }).click();
  await expect(page.getByRole("button", { name: "Retry without live updates" })).toBeVisible();
  expect(filing).toBe(1);
  await page.getByRole("radio", { name: "Financial question" }).check();
  await page.clock.fastForward(59_000);
  await expect(submit).toBeDisabled();
  await page.clock.fastForward(2000);
  await expect(submit).toBeEnabled();
  await submit.click();
  await expect.poll(() => financial).toBe(2);
  await expect(submit).toBeDisabled();
  await page.clock.fastForward(59_000);
  await expect(submit).toBeDisabled();
  await page.clock.resume();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/sign-in\?/);
  await register(page, "cooldown-second-account");
  await createWorkspace(page, "Second account cooldown verification");
  await page.getByRole("link", { name: "Research", exact: true }).click();
  await page.getByLabel("Research question").fill("What was Apple's revenue in FY2024?");
  await expect(submit).toBeEnabled();
});

test("workspace cleanup remains available across reload and hidden from another owner", async ({ page, browser }) => {
  await register(page, "deletion");
  const base = await createWorkspace(page, "Workspace pending cleanup");
  await page.getByLabel("PDF file", { exact: false }).setInputFiles({
    name: "cleanup.pdf", mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"),
  });
  await page.getByRole("button", { name: "Upload PDF" }).click();
  await expect(page.getByText("cleanup.pdf", { exact: true })).toBeVisible();
  const id = base.split("/").at(-1)!;
  const control = "/tmp/finresearch-demo-delete-control";
  const run = (args: string[]) => execFileSync("docker", [...compose, "exec", "-T", "api", ...args], { cwd: repository });
  const confirm = async () => {
    await page.getByRole("button", { name: "Workspace settings" }).click();
    await page.getByRole("button", { name: "Delete workspace" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Delete workspace" }).click();
  };

  // A failure before the server records deletion restores the original content.
  await page.route(`**/api/v1/workspaces/${id}`, route => route.request().method() === "DELETE"
    ? route.fulfill({ status: 503 }) : route.continue());
  await confirm();
  await expect(page.locator("main").getByRole("alert")).toContainText("temporarily unavailable");
  await expect(page.getByText("cleanup.pdf", { exact: true })).toBeVisible();
  await page.unroute(`**/api/v1/workspaces/${id}`);

  run(["sh", "-c", 'printf "%s" "$1" > "$2"', "fixture", id, control]);
  try {
    await confirm();
    await expect(page.getByRole("heading", { name: "Deletion pending" })).toBeVisible();
    await expect(page.getByText("cleanup.pdf", { exact: true })).toHaveCount(0);
    await expect(page.getByRole("navigation", { name: "Workspace" })).toHaveCount(0);
    await page.reload();
    await expect(page.getByRole("button", { name: "Retry cleanup" })).toBeVisible();
    await page.goto("/workspaces");
    const list = page.getByRole("region", { name: "Pending workspace deletions" });
    await expect(list.getByText("Workspace pending cleanup")).toBeVisible();

    const stranger = await browser.newContext({ baseURL: new URL(base).origin });
    try {
      const other = await stranger.newPage();
      await register(other, "stranger");
      await other.goto(base + "/documents");
      await expect(other.locator("main").getByRole("alert")).toContainText("unavailable");
      await expect(other.getByRole("button", { name: "Retry cleanup" })).toHaveCount(0);
    } finally {
      await stranger.close();
    }
    run(["rm", "-f", control]);
    await list.getByRole("button", { name: "Retry cleanup" }).click();
    await expect(list).toHaveCount(0);
    await page.goto(base + "/documents");
    await expect(page.locator("main").getByRole("alert")).toContainText("unavailable");
  } finally {
    run(["rm", "-f", control]);
  }
});
