/**
 * Core workflows against the running FastAPI backend (see playwright.config.ts): real ingestion,
 * embeddings, Chroma and SQLite. Only answer generation uses the labelled extractive test stand-in.
 * Tests run in order and share one fresh workspace.
 */
import { expect, type Page, test } from "@playwright/test";

const file = (name: string, text: string, mimeType = "text/plain") => ({ name, mimeType, buffer: Buffer.from(text) });

const VENDOR = file("Vendor_Onboarding_Guide.md", [
  "# Vendor Onboarding Guide",
  "",
  "Vendor onboarding requires completion of the registration form, submission of required business documents, and a compliance review before activation.",
  "",
  "Vendors handling personal data must also pass a data protection assessment.",
].join("\n"), "text/markdown");
const PROCUREMENT_V1 = file("Procurement_Policy.txt", "Procurement Policy. Purchases above ten thousand dollars require approval from the department head and Finance.");
const PROCUREMENT_V2 = file("Procurement_Policy.txt", "Procurement Policy (revised). Purchases above twenty thousand dollars require approval from Finance. <script>window.__xss = 1</script> Exceptions need a written justification.");
const CORRUPT = file("Corrupt_Scan.pdf", "%PDF-1.4 deliberately corrupt", "application/pdf");

const ADMIN = { email: "admin@e2e.test", password: "e2e admin password" };
const MEMBER = { email: "member@e2e.test", password: "e2e member password" };
const CLIENT = { "X-SmartDocs-Client": "e2e" };

/** Sign in through the API; the session cookie is shared with the page's browser context. */
async function signIn(page: Page, who = ADMIN) {
  const r = await page.request.post("/api/auth/login", { data: who, headers: CLIENT });
  expect(r.ok(), await r.text()).toBe(true);
}

const consoleErrors: string[] = [];

test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ page }) => {
  await signIn(page);
  page.on("console", (m) => {
    // A failed request (e.g. the intentional 404 below) is logged by the browser; app errors are not expected.
    if (m.type() === "error" && !/Failed to load resource/.test(m.text())) consoleErrors.push(m.text());
  });
  page.on("pageerror", (e) => consoleErrors.push(String(e)));
  page.on("dialog", (d) => {
    consoleErrors.push(`unexpected dialog: ${d.message()}`);
    void d.dismiss();
  });
});

test.afterAll(() => {
  expect(consoleErrors, "browser console errors during the run").toEqual([]);
});

async function openUpload(page: Page) {
  await page.goto("/documents");
  await page.getByRole("button", { name: "Upload documents" }).first().click();
  await expect(page.getByRole("dialog", { name: "Upload documents" })).toBeVisible();
  await expect(page.getByText(/up to 25 MB each/)).toBeVisible();
}

async function chooseOption(page: Page, label: string, option: string) {
  await page.getByRole("combobox", { name: label }).click();
  await page.getByRole("option", { name: option, exact: true }).click();
}

const UNCLASSIFIED = "Unclassified \u2014 I'm not sure";

/** Uploads through the dialog. Every upload makes the scope decision: a domain (and optional
 * subdomain), or explicitly "unclassified" (the default here). */
async function uploadFiles(page: Page, files: ReturnType<typeof file>[], scope?: { primary: string; sub?: string }) {
  await openUpload(page);
  await page.getByTestId("upload-input").setInputFiles(files);
  await expect(page.getByRole("button", { name: /Upload and index/ })).toBeDisabled(); // no scope chosen yet
  await chooseOption(page, "Primary knowledge domain", scope?.primary ?? UNCLASSIFIED);
  if (scope?.sub) await chooseOption(page, "Subdomain (optional)", scope.sub);
  await page.getByRole("button", { name: /Upload and index/ }).click();
  await expect(page.getByRole("list", { name: "Upload results" })).toBeVisible({ timeout: 120_000 });
}

test("empty workspace shows honest empty states", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  await expect(page.getByText("No documents yet")).toBeVisible();
  await expect(page.getByText(/^default$/i).first()).toBeVisible(); // workspace pill from /system/info
  await page.goto("/pipeline");
  await expect(page.getByText("No ingestion jobs yet")).toBeVisible();
});

test("client-side validation stops files the server would reject", async ({ page }) => {
  await openUpload(page);
  await page.getByTestId("upload-input").setInputFiles([file("tool.exe", "MZ"), file("empty.txt", "")]);
  await expect(page.getByText(/Unsupported type \(\.exe\)/)).toBeVisible();
  await expect(page.getByText("File is empty")).toBeVisible();
  await expect(page.getByRole("button", { name: /Upload and index/ })).toBeDisabled();
});

test("upload reports partial failure per file", async ({ page }) => {
  await uploadFiles(page, [VENDOR, PROCUREMENT_V1, CORRUPT]);
  const dialog = page.getByRole("dialog", { name: "Upload documents" });
  await expect(dialog.getByText("Partially failed")).toBeVisible();
  await expect(dialog.getByText("2 indexed · 1 failed")).toBeVisible();
  await expect(dialog.getByText(/appears to be corrupt/)).toBeVisible();
  await expect(dialog.getByText("parse_failed")).toBeVisible();
  await dialog.getByRole("button", { name: "Done" }).click();

  const table = page.getByRole("table", { name: "Documents" });
  await expect(table.getByRole("row")).toHaveCount(4);
  await expect(table.getByRole("row", { name: /Corrupt_Scan\.pdf/ }).getByText("Failed")).toBeVisible();
  await expect(table.getByRole("row", { name: /Vendor_Onboarding_Guide\.md/ }).getByText("Indexed")).toBeVisible();
});

test("re-uploading a filename creates a new version; content preview renders text safely", async ({ page }) => {
  await uploadFiles(page, [PROCUREMENT_V2]);
  const dialog = page.getByRole("dialog", { name: "Upload documents" });
  await expect(dialog.getByText("New version")).toBeVisible();
  await expect(dialog.getByText("v2")).toBeVisible();
  await dialog.getByRole("link", { name: "Procurement_Policy.txt" }).click();

  await expect(page.getByRole("heading", { name: /Procurement_Policy\.txt/ })).toBeVisible();
  await page.getByRole("tab", { name: /Versions/ }).click();
  const history = page.getByRole("table", { name: "Version history" });
  await expect(history.getByRole("row", { name: /v2.*Current/ })).toBeVisible();
  await expect(history.getByRole("row", { name: /v1/ }).getByText("Superseded")).toBeVisible();

  // Content opens on the parent-child view: sections (parents), each expandable into its passages.
  await page.getByRole("tab", { name: /Content/ }).click();
  const sections = page.getByRole("list", { name: "Sections" });
  await expect(sections).toContainText("Section #0");
  await page.getByRole("button", { name: "Show full section" }).first().click();
  await expect(sections).toContainText("twenty thousand dollars");
  await expect(sections).toContainText("<script>window.__xss = 1</script>");
  await sections.getByRole("button", { name: /Show passages/ }).first().click();
  await expect(page.getByRole("list", { name: "Passages in this section" })).toContainText("Passage 1");

  // The flat list of embedded passages renders the same text safely.
  await page.getByRole("tab", { name: "Passages" }).click();
  const chunks = page.getByRole("list", { name: "Chunks" });
  await expect(chunks).toContainText("twenty thousand dollars");
  await expect(chunks).toContainText("<script>window.__xss = 1</script>");
  expect(await page.evaluate(() => (window as unknown as { __xss?: number }).__xss)).toBeUndefined();
});

test("admins classify a document into several knowledge domains", async ({ page }) => {
  await page.goto("/taxonomy");
  const tree = page.getByRole("list", { name: "Knowledge domains" });
  await expect(tree).toContainText("Architectural");
  await expect(tree).toContainText("Security & Compliance");

  await page.goto("/documents");
  await page.getByRole("link", { name: "Procurement_Policy.txt" }).click();
  await page.getByRole("tab", { name: /Classification/ }).click();
  const assignments = page.getByRole("list", { name: "Domain assignments" });
  await assignments.getByRole("checkbox", { name: "Business", exact: true }).check();
  await assignments.getByRole("checkbox", { name: "Security & Compliance", exact: true }).check();
  await assignments.getByRole("listitem")
    .filter({ has: page.getByRole("checkbox", { name: "Business", exact: true }) })
    .getByRole("button", { name: /Secondary/ }).click();
  await page.getByLabel("External ID").fill("PROC-001");
  await page.getByRole("button", { name: /Save classification/ }).click();
  await expect(page.getByText("Classification saved")).toBeVisible();
  await expect(page.getByRole("list", { name: "Classification history" })).toContainText("Added Business (primary)");

  await page.goto("/documents?classification=classified");
  const row = page.getByRole("row", { name: /Procurement_Policy\.txt/ });
  await expect(row).toContainText("PROC-001");
  await expect(row).toContainText("Business");
  await expect(row).toContainText("Security & Compliance");
});

test("search, status filter and server-side pagination", async ({ page }) => {
  const notes = Array.from({ length: 12 }, (_, i) =>
    file(`meeting-note-${String(i + 1).padStart(2, "0")}.txt`, `Meeting note ${i + 1}: the team discussed quarterly planning item ${i + 1}.`));
  await uploadFiles(page, notes);
  await expect(page.getByRole("dialog").getByText("12 indexed")).toBeVisible();
  await page.getByRole("dialog").getByRole("button", { name: "Done" }).click();

  await page.goto("/documents?size=10");
  await expect(page.getByText(/Showing/)).toHaveText("Showing 1–10 of 15 documents");
  await page.getByRole("button", { name: "Next page" }).click();
  await expect(page.getByText(/Showing/)).toHaveText("Showing 11–15 of 15 documents");
  await expect(page.getByRole("button", { name: "Next page" })).toBeDisabled();

  await page.getByRole("textbox", { name: "Search by filename" }).fill("MEETING-NOTE-1");
  await expect(page.getByText(/Showing/)).toHaveText("Showing 1–3 of 3 documents"); // case-insensitive: note-10, -11, -12
  await page.getByRole("textbox", { name: "Search by filename" }).fill("");

  await page.goto("/documents?status=failed");
  await expect(page.getByRole("table", { name: "Documents" }).getByRole("row")).toHaveCount(2);
  await expect(page.getByRole("table", { name: "Documents" })).toContainText("Corrupt_Scan.pdf");
});

test("reindex runs to completion and is recorded as a job", async ({ page }) => {
  await page.goto("/documents?q=Vendor");
  await page.getByRole("link", { name: "Vendor_Onboarding_Guide.md" }).click();
  await page.getByRole("button", { name: "Reindex" }).click();
  // Queued for the worker; the job page follows it live until it finishes.
  await expect(page.getByText("Reindex queued: Vendor_Onboarding_Guide.md")).toBeVisible({ timeout: 60_000 });
  await page.getByRole("button", { name: "View job" }).click();
  await expect(page.getByRole("heading", { name: "Reindex job" })).toBeVisible();
  await expect(page.getByText("Succeeded").first()).toBeVisible({ timeout: 60_000 });
  await expect(page.locator("dt", { hasText: /^Verified$/ }).locator("xpath=following-sibling::dd")).toHaveText("1");
});

test("ask returns a cited answer with real retrieved sources", async ({ page }) => {
  await page.goto("/ask");
  await page.getByRole("textbox", { name: "Question" }).fill("What does vendor onboarding require?");
  await page.keyboard.press("Enter");
  await expect(page.getByText(/Test answer \(extractive stand-in, not an LLM\)/)).toBeVisible({ timeout: 60_000 });

  const citation = page.getByRole("button", { name: /^Citation 1: Vendor_Onboarding_Guide\.md/ });
  await expect(citation).toBeVisible();
  await citation.click();
  const source = page.locator("[id^='source-1-']");
  await expect(source).toContainText("Vendor_Onboarding_Guide.md");
  await expect(source).toContainText("Distance");
  await expect(source).toContainText("requires completion of the registration form");
  await expect(page.getByText(/confidence/i)).toHaveCount(0);

  await source.getByRole("link", { name: "Vendor_Onboarding_Guide.md" }).click();
  await expect(page.getByRole("heading", { name: /Vendor_Onboarding_Guide\.md/ })).toBeVisible();
  // The conversation is saved: it is reopened after navigating away and listed under Chats.
  await page.goto("/ask");
  const log = page.getByRole("log", { name: "Conversation" });
  await expect(log.getByText("What does vendor onboarding require?", { exact: true })).toBeVisible();
  await expect(page.getByRole("list", { name: "Conversations" })).toContainText("What does vendor onboarding require?");

  // How it was answered: real index facts and the server-measured trace, kept with the saved turn.
  await log.getByRole("button", { name: /^How it was answered/ }).click();
  await expect(page.getByText("Embedding dimensions").locator("..")).toContainText("384");
  await expect(page.getByText("Vector search")).toBeVisible();
  await expect(page.getByText("Passages you may read")).toBeVisible();

  // A follow-up in the same chat is understood from the previous question.
  await page.getByRole("textbox", { name: "Question" }).fill("can you give me a more detailed answer");
  await page.keyboard.press("Enter");
  await expect(log.getByText(/Understood as a follow-up/)).toContainText("What does vendor onboarding require?", { timeout: 60_000 });
  await expect(log.getByText(/Test answer \(extractive stand-in, not an LLM\)/)).toHaveCount(2);
});

test("asking one document searches only that document and marks cited sources", async ({ page }) => {
  await page.goto("/documents?q=Procurement_Policy");
  await page.getByRole("link", { name: "Procurement_Policy.txt" }).click();
  await page.getByRole("link", { name: "Ask this document" }).click();
  await expect(page.getByRole("button", { name: "Documents to search: Procurement_Policy.txt" })).toBeVisible();

  // A vendor question would normally retrieve the vendor guide; scoped, only the policy is searched.
  await page.getByRole("textbox", { name: "Question" }).fill("What approval does a vendor purchase require?");
  await page.keyboard.press("Enter");
  await expect(page.getByText(/Test answer \(extractive stand-in, not an LLM\)/)).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText("Searched only")).toBeVisible();
  await page.getByRole("button", { name: /^Sources/ }).click();
  const sources = page.locator("li[id^='source-']");
  await expect(sources.first()).toBeVisible();
  for (const row of await sources.all()) await expect(row).toContainText("Procurement_Policy.txt");
  await expect(page.locator("[id^='source-1-']")).toContainText("Cited");

  // The policy says nothing about onboarding: with the real embedding model, the answer says
  // so instead of answering from unrelated passages (Phase 5 evidence check).
  await page.getByRole("textbox", { name: "Question" }).fill("What does vendor onboarding require?");
  await page.keyboard.press("Enter");
  await expect(page.getByText(/couldn't find sufficient evidence in the documents you can access/).first()).toBeVisible({ timeout: 60_000 });
});

test("pipeline inspector shows stage failures and retry results honestly", async ({ page }) => {
  await page.goto("/pipeline");
  await page.getByRole("tab", { name: /Partially failed/ }).click();
  await expect(page.getByRole("table", { name: "Ingestion jobs" }).getByRole("row")).toHaveCount(2);
  await page.getByRole("table", { name: "Ingestion jobs" }).getByRole("link", { name: "Upload" }).click();

  await expect(page.getByRole("heading", { name: "Upload job" })).toBeVisible();
  await expect(page.locator("dt", { hasText: /^Received$/ }).locator("xpath=following-sibling::dd")).toHaveText("3");
  const failedItem = page.locator("text=Corrupt_Scan.pdf").locator("xpath=ancestor::div[contains(@class,'rounded-lg')][1]");
  await expect(failedItem).toContainText("parse_failed");
  await expect(failedItem.getByRole("list", { name: "Pipeline stages" })).toContainText("Parse");

  await page.getByRole("button", { name: /Retry failed items/ }).click();
  await expect(page.getByRole("heading", { name: "Retry job" })).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText("parse_failed").first()).toBeVisible({ timeout: 60_000 }); // a corrupt file stays corrupt
  await expect(page.getByText("Failed").first()).toBeVisible(); // permanent: not retried automatically
});

test("delete removes a document and keeps a tombstone", async ({ page }) => {
  await page.goto("/documents?q=meeting-note-12");
  await page.getByRole("link", { name: "meeting-note-12.txt" }).click();
  await page.getByRole("button", { name: "Delete" }).click();
  const dialog = page.getByRole("alertdialog");
  await dialog.getByRole("button", { name: "Delete document" }).click();
  await expect(page).toHaveURL(/\/documents$/);
  await expect(page.getByText(/1 vector, 1 chunk and 1 stored file removed/)).toBeVisible();
  await expect(page.getByText(/Showing/)).toContainText("of 14 documents");
  await page.goto("/documents?status=deleted");
  await expect(page.getByRole("table", { name: "Documents" })).toContainText("meeting-note-12.txt");
});

test("overview and index pages show real, consistent numbers", async ({ page }) => {
  const stats = await (await page.request.get("/api/index/stats")).json();
  await page.goto("/");
  const tile = page.getByText("Searchable vectors", { exact: true }).locator("xpath=ancestor::div[contains(@class,'rounded-lg')][1]");
  await expect(tile).toContainText(String(stats.served_vectors));
  await expect(page.getByText("SQL and vector index agree")).toBeVisible();

  // The consistency check now lives in the Chroma component of System health (the old URL redirects).
  await page.goto("/index");
  await expect(page).toHaveURL(/\/system\?component=chroma$/);
  const chroma = page.getByRole("region", { name: "Chroma details" });
  await chroma.getByRole("button", { name: "Run full verification" }).click();
  await expect(chroma.getByText("Missing in Chroma").locator("..")).toContainText("0");
  await expect(chroma.getByText("Orphaned in Chroma").locator("..")).toContainText("0");
});

test("system health shows the live topology of the running services", async ({ page }) => {
  // Activity for the pipelines to be judged by: one upload (processed by the real worker thread) and one question.
  const up = await page.request.post("/api/add_docs", {
    headers: CLIENT, multipart: { files: file("Health_Check_Notes.txt", "Health check notes: the status page refreshes every fifteen seconds.") },
  });
  expect(up.ok(), await up.text()).toBe(true);
  const docId = (await up.json()).documents[0].document_id;
  await expect.poll(async () => (await (await page.request.get(`/api/documents/${docId}`)).json()).status, { timeout: 60_000 }).toBe("indexed");
  expect((await page.request.get("/api/ask", { params: { query: "How often does the status page refresh?" } })).ok()).toBe(true);

  const topo = await (await page.request.get("/api/system/topology")).json();
  const status = Object.fromEntries(topo.nodes.map((n: { id: string; status: string }) => [n.id, n.status]));
  // Real probes against the e2e stack: SQLite, embedded Chroma, the real embedding model, the worker's heartbeats.
  expect(status).toMatchObject({ database: "ok", chroma: "ok", embedding: "ok", worker: "ok", orchestration: "ok", answer: "ok" });
  // An earlier test uploads a deliberately corrupt PDF: extraction is then honestly "degraded"
  // (a failure within the hour), never "down" (the latest run succeeded) or "idle".
  expect(["ok", "degraded"]).toContain(status.extraction);
  expect(Object.values(status)).not.toContain("down");

  await page.goto("/system");
  const ingestion = page.getByRole("group", { name: "Ingestion pipeline topology" });
  await expect(ingestion.getByRole("button", { name: /^Ingestion worker: Healthy/ })).toBeVisible();
  await expect(ingestion.locator('[data-edge="i:api-worker"]')).toHaveAttribute("data-enabled", "true");
  await expect(ingestion.locator('[data-edge="i:api-extraction"]')).toHaveAttribute("data-enabled", "false");
  const query = page.getByRole("group", { name: "Query pipeline topology" });
  await query.getByRole("button", { name: /^LLM:/ }).click();
  await expect(page.getByRole("region", { name: "LLM details" })).toContainText("extractive test stand-in");
});

test("unknown records and routes show clear states", async ({ page }) => {
  await page.goto("/documents/does-not-exist");
  await expect(page.getByText("This document doesn't exist in this workspace")).toBeVisible();
  await page.goto("/nowhere");
  await expect(page.getByText("There's nothing at this address")).toBeVisible();
});

test("sign-in is required and members see only the documents they upload", async ({ browser, page }) => {
  // Signed out: every page redirects to the login screen.
  const anonymous = await browser.newContext();
  const anon = await anonymous.newPage();
  await anon.goto("/documents");
  await expect(anon).toHaveURL(/\/login\?next=%2Fdocuments/);
  expect((await anon.request.get("/api/documents")).status()).toBe(401);

  // The admin creates a member.
  const added = await page.request.post("/api/admin/members", {
    headers: CLIENT, data: { email: MEMBER.email, display_name: "E2E Member", role: "member", password: MEMBER.password },
  });
  expect(added.ok(), await added.text()).toBe(true);
  const adminDocs = (await (await page.request.get("/api/documents")).json()).documents;

  // The member signs in through the form (a wrong password first).
  await anon.goto("/login");
  await anon.getByLabel("E-mail").fill(MEMBER.email);
  await anon.getByLabel("Password", { exact: true }).fill("not the password");
  await anon.getByRole("button", { name: /Sign in/ }).click();
  await expect(anon.getByRole("alert")).toContainText("Invalid e-mail or password");
  await anon.getByLabel("Password", { exact: true }).fill(MEMBER.password);
  await anon.getByRole("button", { name: "Show password" }).click();
  await expect(anon.getByLabel("Password", { exact: true })).toHaveAttribute("type", "text");
  await anon.getByRole("button", { name: /Sign in/ }).click();
  await expect(anon).toHaveURL(/\/ask$/);

  // The member uploads a document and sees only that one, none of the admin's.
  await anon.goto("/documents");
  await expect(anon.getByRole("button", { name: /Upload documents/ }).first()).toBeVisible();
  const uploaded = await anon.request.post("/api/add_docs", {
    headers: CLIENT, multipart: { files: file("Member_Notes.txt", "Member notes: the team offsite is planned for the spring.") },
  });
  expect(uploaded.ok(), await uploaded.text()).toBe(true);
  await anon.reload();
  const rows = anon.getByRole("table", { name: "Documents" }).getByRole("row");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(1)).toContainText("Member_Notes.txt");
  const other = adminDocs.find((d: { status: string }) => d.status !== "deleted");
  expect((await anon.request.get(`/api/documents/${other.id}`)).status()).toBe(404);

  // The member's Pipeline page loads, and its totals cover only the member's own job.
  await anon.goto("/pipeline");
  await expect(anon.getByRole("table", { name: "Ingestion jobs" }).getByRole("row")).toHaveCount(2);
  await expect(anon.getByText("Something went wrong")).toHaveCount(0);
  const memberMetrics = await (await anon.request.get("/api/ingestion/metrics")).json();
  expect(memberMetrics.jobs_total).toBe(1);

  await anon.goto("/members");
  await expect(anon.getByText("Your role doesn't include this page")).toBeVisible();

  // The admin sees everything, including who uploaded the member's document.
  await page.goto("/documents");
  await expect(page.getByText("Uploaded by member@e2e.test")).toBeVisible();
  await anonymous.close();
});

test("uploads are classified with the uploader's chosen domain and subdomain", async ({ page }) => {
  await uploadFiles(page, [file("Access_Review_Standard.txt", "Access review standard: privileged accounts are reviewed every quarter by the identity team.")],
    { primary: "Security & Compliance", sub: "Identity and access management" });
  const dialog = page.getByRole("dialog", { name: "Upload documents" });
  await expect(dialog.getByText("Classified under Security & Compliance \u203a Identity and access management")).toBeVisible();
  await dialog.getByRole("link", { name: "Access_Review_Standard.txt" }).click();
  await page.getByRole("tab", { name: /Classification/ }).click();
  const summary = page.getByLabel("Assigned classification");
  await expect(summary).toContainText("Security & Compliance \u203a Identity and access management");
  await expect(summary).toContainText("Set at upload");
  await expect(page.getByRole("list", { name: "Classification history" })).toContainText("Set at upload");
});

test("evaluation runs the seed dataset on the real retrieval stack without touching the workspace", async ({ page }) => {
  const docsBefore = (await (await page.request.get("/api/documents")).json()).total;
  await page.goto("/evaluation");
  await expect(page.getByText("No evaluation runs yet")).toBeVisible();
  await chooseOption(page, "Dataset", "seed v0.1.0"); // other datasets (e.g. the domain test pack) sit alongside it
  const run = page.getByRole("button", { name: "Run evaluation" });
  await expect(run).toBeDisabled(); // the seed's labels are not verified yet: an explicit opt-in is required
  await page.getByRole("checkbox", { name: /unverified labels/ }).check();
  await run.click();
  await expect(page.getByText("Preliminary result: not a retrieval baseline")).toBeVisible({ timeout: 120_000 });
  const rows = page.getByRole("table", { name: "Evaluation runs" }).getByRole("row");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(1)).toContainText("succeeded");
  await expect(page.getByText(/8 \(6 scored, 0 with label errors\)/)).toBeVisible();

  await page.getByRole("button", { name: /How quickly must a SEV1 incident be acknowledged/ }).click();
  await expect(page.getByRole("heading", { name: "Expected passages" })).toBeVisible();
  await expect(page.getByText(/Retrieved \(top 10\)/)).toBeVisible();

  const runs = await (await page.request.get("/api/evaluations")).json();
  expect(runs.runs[0].embedding_model).toBe((await (await page.request.get("/api/system/info")).json()).embedding_model);
  expect((await (await page.request.get("/api/documents")).json()).total).toBe(docsBefore); // corpus lives elsewhere
});

test("a temporary upload is removed with its chunks and vectors at sign-out, and nothing else is", async ({ page }) => {
  const stats = async () => (await (await page.request.get("/api/index/stats")).json());
  const before = await stats();
  const docsBefore = (await (await page.request.get("/api/documents")).json()).total;

  await openUpload(page);
  await page.getByTestId("upload-input").setInputFiles([file("Scratch_Notes.txt", "Scratch notes: the quarterly drill uses the blue runbook.")]);
  await chooseOption(page, "Primary knowledge domain", UNCLASSIFIED);
  await page.getByRole("checkbox", { name: /Temporary: delete when I sign out/ }).check();
  await page.getByRole("button", { name: /Upload and index/ }).click();
  await expect(page.getByRole("list", { name: "Upload results" })).toBeVisible({ timeout: 120_000 });
  const listed = await (await page.request.get("/api/documents", { params: { q: "Scratch_Notes" } })).json();
  const id = listed.documents[0].id;
  expect(listed.documents[0].temporary).toBe(true);
  await expect.poll(async () => (await (await page.request.get(`/api/documents/${id}`)).json()).status, { timeout: 60_000 }).toBe("indexed");
  await expect.poll(async () => (await stats()).served_vectors).toBeGreaterThan(before.served_vectors);
  await page.goto("/documents");
  await expect(page.getByRole("row", { name: /Scratch_Notes\.txt/ })).toContainText("Temporary");

  // Sign out through the menu, then back in: the document and everything derived from it are gone.
  await page.getByRole("button", { name: "Account and workspace" }).click();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/login/);
  await signIn(page);
  expect((await page.request.get(`/api/documents/${id}`)).status()).toBe(404);
  const after = await stats();
  expect(after.served_vectors).toBe(before.served_vectors);
  expect(after.chroma_vectors).toBe(before.chroma_vectors);
  expect(after.sql_chunks).toBe(before.sql_chunks);
  expect(after.consistent).toBe(true);
  expect((await (await page.request.get("/api/documents")).json()).total).toBe(docsBefore);
});
