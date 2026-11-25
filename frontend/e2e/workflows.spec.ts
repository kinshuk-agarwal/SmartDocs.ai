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

async function uploadFiles(page: Page, files: ReturnType<typeof file>[]) {
  await openUpload(page);
  await page.getByTestId("upload-input").setInputFiles(files);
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
  await expect(page.getByText("Reindexed Vendor_Onboarding_Guide.md")).toBeVisible({ timeout: 60_000 });
  await page.getByRole("button", { name: "View job" }).click();
  await expect(page.getByRole("heading", { name: "Reindex job" })).toBeVisible();
  await expect(page.getByText("Succeeded").first()).toBeVisible();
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
  const source = page.locator("#source-1");
  await expect(source).toContainText("Vendor_Onboarding_Guide.md");
  await expect(source).toContainText("Distance");
  await expect(source).toContainText("requires completion of the registration form");
  await expect(page.getByText(/confidence/i)).toHaveCount(0);

  await expect(page.getByText("Embedding dimensions").locator("..")).toContainText("384");
  await page.getByRole("tab", { name: /Trace/ }).click();
  await expect(page.getByText("Vector search")).toBeVisible(); // real, server-measured trace
  await expect(page.getByText("Passages you may read")).toBeVisible();

  await source.getByRole("link", { name: "Vendor_Onboarding_Guide.md" }).click();
  await expect(page.getByRole("heading", { name: /Vendor_Onboarding_Guide\.md/ })).toBeVisible();
  await page.goto("/ask");
  await expect(page.getByText("This session")).toBeVisible(); // session survives navigation
});

test("asking one document searches only that document and marks cited sources", async ({ page }) => {
  await page.goto("/documents?q=Procurement_Policy");
  await page.getByRole("link", { name: "Procurement_Policy.txt" }).click();
  await page.getByRole("link", { name: "Ask this document" }).click();
  await expect(page.getByRole("button", { name: "Documents to search: Procurement_Policy.txt" })).toBeVisible();

  // A vendor question would normally retrieve the vendor guide; scoped, only the policy is searched.
  await page.getByRole("textbox", { name: "Question" }).fill("What does vendor onboarding require?");
  await page.keyboard.press("Enter");
  await expect(page.getByText(/Test answer \(extractive stand-in, not an LLM\)/)).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText("Searched only")).toBeVisible();
  const sources = page.locator("li[id^='source-']");
  await expect(sources.first()).toBeVisible();
  for (const row of await sources.all()) await expect(row).toContainText("Procurement_Policy.txt");
  await expect(page.locator("#source-1")).toContainText("Cited");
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
  await expect(page.getByText("parse_failed").first()).toBeVisible(); // a corrupt file stays corrupt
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

  await page.goto("/index");
  await page.getByRole("button", { name: "Run full verification" }).click();
  await expect(page.getByText("Missing in Chroma").locator("..")).toContainText("0");
  await expect(page.getByText("Orphaned in Chroma").locator("..")).toContainText("0");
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
  await anon.goto("/members");
  await expect(anon.getByText("Your role doesn't include this page")).toBeVisible();

  // The admin sees everything, including who uploaded the member's document.
  await page.goto("/documents");
  await expect(page.getByText("Uploaded by member@e2e.test")).toBeVisible();
  await anonymous.close();
});
