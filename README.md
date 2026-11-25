SmartDocs AI – Enterprise Knowledge Assistant
============================================

Overview
--------
SmartDocs AI is a FastAPI Retrieval-Augmented Generation (RAG) service with a React web app.
Upload PDF / TXT / MD / CSV files and ask natural-language questions. Answers are grounded in your
documents, and every answer returns the exact chunks it was generated from.

Architecture
------------
- **SQL database (system of record)**: tenants, documents, document versions, parent and child
  chunks (including their text), per-chunk index records, ingestion jobs / items / stages, the
  tenant's taxonomy (knowledge domains, document types, metadata fields), document classifications
  and audit events. SQLite locally via SQLAlchemy 2 + Alembic; the schema is PostgreSQL-compatible.
- **Chroma (retrieval index)**: one collection per index version (`smartdocs_chunks_v2`), bound to
  one embedding model. Every vector is a child chunk with an explicit, deterministic ID and a matching
  SQL row; its metadata carries the document's taxonomy references (IDs only). Retrieval results are
  hydrated from SQL, so only live, current, verified chunks are ever cited.

```
smartdocs_ai/
  main.py            FastAPI app and endpoints
  config.py          Settings from environment / .env
  principal.py       Who is calling and what their role allows (single-workspace: configured)
  db/                SQLAlchemy models, session, Alembic helpers
  migrations/        Alembic migration scripts
  ingestion.py       Upload / version / reindex / retry / delete pipeline with stage tracking
  chunking.py        Parent-child (default) and flat chunking, stable chunk IDs
  taxonomy.py        Knowledge domains, starter templates, document types, metadata fields
  classification.py  Document classification, provenance, in-place vector metadata sync
  rag_pipeline.py    Parsing, retrieve-then-generate QA
  embedding.py       Batched embedding with retries and honest accounting
  vector_store.py    Chroma collection wrapper (explicit IDs, verification, metadata patches)
  queries.py         Read-side queries: documents, chunks, jobs, metrics, index stats
  schemas.py         Pydantic request / response models
  uploads.py         Filename sanitising, upload validation, safe storage
  cli.py             migrate / status / import-files / recover / rechunk
frontend/            React + TypeScript web app (Vite, Tailwind CSS, shadcn/ui, React Router, TanStack Query)
  src/lib/api/       Typed API client; schema.d.ts is generated from the backend's OpenAPI spec
  src/features/      Overview, Ask, Documents, Pipeline, Index & Storage, Taxonomy, Settings
  e2e/               Playwright tests against the real backend
tests/               pytest suite (no network, no API keys required)
```

Setup
-----
Requires Python 3.13 (tested with 3.13.2), Node.js 22.12+ (tested with 22.14), and either Ollama
(`ollama pull llama3.2`, the default) or an OpenAI key for answer generation.

```powershell
py -3.13 -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt        # runtime + test deps (or requirements-lock.txt for the exact env)
copy .env.example .env                     # then edit
python -m smartdocs_ai.cli migrate         # create / upgrade the database
cd frontend; npm ci; cd ..                 # web app dependencies (package-lock.json)

# The first tenant admin (prompts for a password, at least 10 characters):
python -m smartdocs_ai.cli create-user --email you@example.com --name "Your Name" --role tenant_admin
```
Sign in at http://localhost:5173 with that account, then add everyone else under **Members**.
Alternatively set `BOOTSTRAP_ADMIN_EMAIL` and `BOOTSTRAP_ADMIN_PASSWORD` before the first start: the API
creates that admin only while the database has no accounts (change the password after signing in).

Run
---
```powershell
uvicorn smartdocs_ai.main:app --reload --port 8000     # API (applies migrations if AUTO_MIGRATE=true)
cd frontend; npm run dev                               # web app on http://localhost:5173 (second terminal)
python -m smartdocs_ai.cli status                      # DB revision + SQL/Chroma consistency check
```
The web app calls `/api/...`; Vite proxies that to `http://127.0.0.1:8000` (override with
`SMARTDOCS_API_TARGET`). For a production build run `npm run build`, then `npm run preview`
(port 4173), or serve `frontend/dist` behind a reverse proxy that forwards `/api` to the API.

Interactive API docs: http://localhost:8000/docs

Tests
-----
```powershell
pytest                                   # backend: unit, API, ingestion, migration, contract tests
cd frontend
npm run typecheck                        # TypeScript
npm test                                 # Vitest + Testing Library (mocked API)
npm run test:e2e                         # Playwright: real backend + production build in Microsoft Edge
npm run gen:api                          # regenerate the typed client after changing the API
```
`npm run test:e2e` starts its own backend on port 8765 with isolated storage in `frontend/e2e/.storage`
(real SQLite, Chroma and embeddings). Answers in that run come from a labelled extractive test
stand-in, so no LLM server is needed. Set `PW_CHANNEL=chrome` (or empty for bundled Chromium) to
change the browser. `tests/test_openapi_snapshot.py` fails if the API changes without regenerating
the frontend contract.

On Windows, run frontend tools through the npm scripts: they start each tool from the on-disk path
spelling (`frontend/scripts/canonical.mjs`). A terminal opened in a lower-case `c:` path otherwise
makes the bundler load React twice.

Database migrations
-------------------
```powershell
python -m smartdocs_ai.cli migrate                         # = alembic upgrade head
alembic upgrade head                                       # equivalent, using alembic.ini
alembic revision --autogenerate -m "describe change"       # after changing db/models.py
alembic downgrade -1
```
`DATABASE_URL` selects the database (default `sqlite:///storage/smartdocs.db`). For PostgreSQL,
install a driver (e.g. `psycopg[binary]`) and set `DATABASE_URL=postgresql+psycopg://...`.

Ingestion model
---------------
- A **document** is identified by its filename within a tenant. Uploading the same filename with
  new content creates a new **version**; the previous version keeps serving until the new one is
  fully indexed, then its vectors are retired.
- Identical content (SHA-256) that is already indexed is reported as a **duplicate** and not
  re-embedded, even under a different filename.
- Each upload runs as an **ingestion job**. Each file passes through recorded stages:
  `store → parse → chunk → persist_chunks → embed → index → verify`. Every vector write is
  verified by reading the IDs back from Chroma.
- A batch can **partially fail**: good files are indexed, failed ones are recorded with an error
  code. Failed or interrupted jobs can be retried. Jobs left running by a crash are marked
  `interrupted` at the next startup.
- Job metrics (documents, pages, characters, chunks, embedding attempts / successes / failures,
  vectors written / verified, model, dimensions, duration, retries) are computed from persisted
  rows when the job finishes.

Parent-child chunking
---------------------
A document version is chunked like a notebook: **parent chunks** are sections (≈ 2,000 tokens),
**child chunks** are passages (≈ 400 tokens, 50 tokens overlap) inside one parent.

- Both are stored in SQL with their canonical text, version, character offsets (`start_index` /
  `end_index` in the version's extracted text), pages or CSV rows, and Markdown section titles.
  Only children are embedded and indexed; their Chroma metadata carries `parent_chunk_id`.
- Parents may span pages; children never cross a page or row boundary, so citations stay exact.
- IDs are deterministic (`uuid5` of version, chunking parameters, position and text hash): retry and
  reindex reuse rows and vectors instead of duplicating them; changing the parameters replaces them.
- Old versions keep their parent and child rows (readable with `?version_id=`); their vectors are
  retired when a newer version is served.
- Sizes are configuration, not limits. Token counts are an approximation (words and punctuation),
  independent of the embedding model.

| Variable | Default | Meaning |
|---|---|---|
| `CHUNKING_MODE` | `parent_child` | `parent_child`, or `flat` (the Phase 0.1 character splitter) |
| `PARENT_CHUNK_TOKENS` / `PARENT_CHUNK_OVERLAP_TOKENS` | `2000` / `0` | Section size and overlap |
| `CHILD_CHUNK_TOKENS` / `CHILD_CHUNK_OVERLAP_TOKENS` | `400` / `50` | Passage size and overlap |
| `CHUNK_SIZE` / `CHUNK_OVERLAP` | `1000` / `100` | Characters, `flat` mode only |

Documents indexed before Phase 3 keep their flat chunks (still searchable) until re-indexed:
```powershell
python -m smartdocs_ai.cli rechunk --dry-run   # what would change
python -m smartdocs_ai.cli rechunk             # re-index documents chunked with another strategy
```
Each document keeps serving its old chunks until the new ones are verified.

Knowledge domains, taxonomy and classification
----------------------------------------------
Every workspace (tenant) owns its taxonomy; nothing in it is hard-coded.

- **Knowledge domains** say which area of knowledge a document belongs to. They can be nested
  (up to 5 levels), renamed, described, given aliases and an external ID, reordered, moved,
  disabled, and deleted when unused. A new workspace is seeded once with four starter templates:
  *Architectural*, *Operational*, *Security & Compliance* and *Business*, each with a few
  subdomains (configure with `TAXONOMY_SEED_TEMPLATES`, e.g. `operational,business`, or `none`).
  Templates can be (re)applied later; they only add what is missing and never change existing entries.
- **Document types** (policy, runbook, …) and **custom metadata fields** (string, text, number,
  boolean, date, choice list, URL) are separate, tenant-defined lists. A starter set of generic
  document types is seeded (`TAXONOMY_SEED_DOCUMENT_TYPES=false` to skip).
- **Classification**: a document can belong to any number of domains (and subdomains), with an
  optional single *primary* domain. It also has an optional document type, external ID, custom
  metadata values and a status: `unclassified`, `classified` or `needs_classification` (an explicit
  review flag). Classification is document-level, so it applies to every version.
- **Provenance**: each domain assignment records its source (`manual`, `api`, `import`, `rule`),
  optional confidence, who assigned it and when. Unchanged assignments keep their provenance;
  corrections are re-attributed. Every change is in the audit log with a before/after snapshot.
- **Validation**: duplicate names (among siblings), keys, aliases and external IDs are rejected per
  tenant; so are unknown or other-tenant parents, cycles and too-deep nesting. Entries that are in
  use (assigned domains, used types, fields with values, domains with subdomains) cannot be deleted;
  disable them instead, which keeps existing classifications intact.
- **Index sync**: classification changes patch the taxonomy references (`domain_ids`,
  `primary_domain_id`, `document_type_id`, `external_id`, `classification_revision`) on the
  document's indexed vectors in place: no re-parsing or re-embedding. Renaming a domain changes
  nothing in the index (references are IDs). If the patch fails, the change is still saved, the
  document is reported as stale (`index_metadata_stale`, `/index/stats` → `documents_metadata_stale`)
  and `POST /documents/{id}/classification/sync` (or the next reindex) completes it.

Authentication and access
-------------------------
**Accounts and sessions.** Local accounts only (no SSO yet), created by a tenant admin (Members page /
`POST /admin/members`), by `cli create-user`, or once by the bootstrap settings; there is no
self-registration. Passwords are hashed with scrypt (standard library) and must be at least 10
characters. Signing in sets an HttpOnly, SameSite=Lax session cookie; the database stores only a
SHA-256 of the token. Sessions end after `SESSION_TTL_HOURS` (12), after `SESSION_IDLE_MINUTES` (120)
without use, on sign-out, on a password change or reset, and when the membership is disabled or removed.
After `LOGIN_MAX_FAILURES` (5) failed attempts an e-mail is locked for `LOGIN_LOCKOUT_MINUTES` (5).
State-changing requests must carry the `X-SmartDocs-Client` header (the web app sends it); other
origins get no CORS grant unless listed in `CORS_ORIGINS`. Behind HTTPS set `SESSION_COOKIE_SECURE=true`.

**Tenants.** A user can belong to several workspaces (tenants) through memberships and switches between
them in the account menu. The tenant of every request is the session's active membership; tenant IDs in
requests are never trusted (`POST /auth/switch-tenant` only accepts the user's own memberships).
New workspaces: `python -m smartdocs_ai.cli create-tenant ID --name "Name"`.

**Roles** (capabilities are code, see `smartdocs_ai/access.py`):

| Capability | Tenant admin | Knowledge manager | Member |
|---|---|---|---|
| Ask, read permitted documents, own query history | yes | yes | yes |
| Upload, reindex, delete, retry; classify documents | yes | yes (permitted documents) | - |
| Ingestion jobs | all | started by them or fully permitted | - |
| Edit domain content (name, description, aliases) and add subdomains | yes | within granted domains | - |
| Analytics (Overview, Index & Storage, metrics) | yes | with all-domains access | - |
| Taxonomy structure, templates, document types, metadata fields | yes | - | - |
| Members, roles, domain grants, document overrides, everyone's queries | yes | - | - |

**Document visibility** is chosen with `DOCUMENT_VISIBILITY` (deterministic either way, never decided by a model):

*`owner` (default) - private uploads.*
1. Tenant admins see and manage every document of their tenant, and see who uploaded each one.
2. Everyone else (knowledge managers and members) sees only the documents **they uploaded**, plus documents
   a tenant admin shares with them from the document's **Access** tab (*allow*; a *deny* removes a share).
3. Everyone can upload. Only the uploader or a tenant admin can reindex, replace or delete a document
   (a shared document is read-only: 403 `not_owner`).
4. Filenames and duplicate detection are per uploader: two people can upload `report.pdf`, or the same
   file, and each gets their own document. Re-uploading your own filename creates a new version.
5. Domain grants and "all domains" are ignored for visibility in this mode (classification still works),
   and the Overview / Index pages (tenant-wide numbers) are for tenant admins only.

Documents uploaded before accounts existed (or with the CLI) have no uploader and are visible only to
tenant admins until shared. Migration `0004` adds `documents.owner_user_id` and backfills it from the
ingestion job that created each document when that job recorded a user.

*`domain` - knowledge-domain access* (the Phase 4 rules):
1. Tenant admins read every document of their tenant.
2. A per-document **deny** for a member hides it (wins over everything below).
3. Members with **all domains** read every other document.
4. A per-document **allow** shows it.
5. Otherwise the document must be classified and **every** knowledge domain it is assigned to must be
   granted to the member (a grant can include subdomains). Access to one of several domains is not enough.
6. Unclassified documents are visible only through rules 1, 3 and 4.

Classification says what a document is about; these rules consume it. The same rule is compiled into
one SQL condition used for lists and counts, document/chunk/section/classification reads, the vector
search filter, SQL hydration of search hits, section expansion, ingestion jobs and taxonomy counts.
Hidden documents behave exactly like missing ones (same 404 message; absent from totals, citations and
answers). In `domain` mode, knowledge managers who upload documents get an explicit *allow* on what they create.

**Query history.** Every question is logged with its answer, sources, knowledge areas and a timing trace.
Members see their own history (History page); tenant admins can see everyone's.

API
---
| Method | Path | Purpose |
|---|---|---|
| POST | `/add_docs` | Upload files (multipart `files`) |
| GET | `/ask?query=&k=[&document_id=&domain_id=]` | Answer from the documents the user may read, with sources, knowledge areas and a trace |
| GET | `/system/info` | Client-safe configuration: models, index, limits (no paths or secrets) |
| GET | `/store_info` | Vector count for the active tenant in the active collection |
| GET | `/cluster_summary?k=&labels=` | Topic clusters over served chunks |
| GET | `/documents?limit=50&offset=0[&q=&status=&include_deleted=true&domain_id=&include_subdomains=true&document_type_id=&classification=]` | List documents (newest first; `limit` ≤ 200; `q` searches filename and external ID; each row has its domains and type; returns `total`, `limit`, `offset`) |
| GET | `/documents/{id}/chunks?limit=50&offset=0[&version_id=&parent_id=]` | Indexed (child) chunk text of the current (or given) version, in order; `parent_id` lists one section's passages |
| GET | `/documents/{id}/parents?limit=50&offset=0[&version_id=]` | Parent chunks (sections) of the current (or given) version |
| POST | `/auth/login`, `/auth/logout` | Sign in (sets the session cookie) / sign out |
| GET | `/auth/session` | Current user, workspace, role, permissions, memberships |
| POST | `/auth/switch-tenant`, `/auth/password` | Switch to another of the user's workspaces / change password |
| GET | `/health` | Unauthenticated liveness probe |
| GET / POST | `/admin/members` | Members of the workspace / add one (tenant admins) |
| PATCH / DELETE | `/admin/members/{id}` | Role, status, all-domains access / remove |
| POST / PUT | `/admin/members/{id}/password`, `/admin/members/{id}/scopes` | Reset password / replace domain grants |
| GET / PUT | `/documents/{id}/access` | Who can read a document and why / per-member allow-deny overrides |
| GET | `/queries[?scope=mine|all]`, `/queries/{id}` | Query history (own; everyone's for tenant admins) |
| GET / PATCH | `/documents/{id}/classification` | Read / change domains, primary, type, external ID, metadata, review flag |
| POST | `/documents/{id}/classification/sync` | Re-apply taxonomy references to the document's vectors |
| GET | `/documents/{id}/classification/history` | Classification audit trail |
| GET / POST | `/taxonomy/domains` | List (tree order) / create knowledge domains (create: admin) |
| GET / PATCH / DELETE | `/taxonomy/domains/{id}` | Read / rename, move, enable, alias… / delete if unused (admin) |
| POST | `/taxonomy/domains/reorder` | Reorder the subdomains of one parent (admin) |
| GET / POST | `/taxonomy/templates`, `/taxonomy/templates/apply` | Starter templates and their status / add missing template domains (admin) |
| GET / POST / PATCH / DELETE | `/taxonomy/document-types[/{id}]` | Document types (writes: admin) |
| GET / POST / PATCH / DELETE | `/taxonomy/metadata-fields[/{id}]` | Custom metadata fields (writes: admin) |
| GET | `/documents/{id}` | Document detail with version history |
| DELETE | `/documents/{id}` | Delete vectors, chunks and files (keeps a tombstone and audit record) |
| POST | `/documents/{id}/reindex` | Re-run the pipeline for the current version |
| GET | `/ingestion/jobs?limit=50&offset=0[&status=]`, `/ingestion/jobs/{id}` | Job list (newest first; `limit` ≤ 500; returns `total`) and job status, items, stages, metrics |
| POST | `/ingestion/jobs/{id}/retry` | Retry failed items of a failed or interrupted job |
| GET | `/ingestion/metrics` | Pipeline totals across jobs |
| GET | `/index/stats[?verify=true]` | SQL vs Chroma counts; `verify` diffs every ID |

Every endpoint except login, logout and `/health` requires a session (401 `not_authenticated`,
`session_expired` or `session_invalid` otherwise); a missing permission is 403 `forbidden`.

Every error is returned as `{"detail": "...", "code": "..."}`, sometimes with context fields such as
`job_id` or `document_id`. Validation failures are 422 with `code: "validation_error"` and an `errors`
list (`loc`, `msg`, `type`). Unexpected failures are 500 `{"detail": "Internal server error", "code":
"internal_error"}`. Error messages never contain server paths, provider responses or stack traces; the
full exception is written to the server log.

All timestamps are UTC ISO 8601 with a `Z` suffix, e.g. `2026-11-20T12:34:09.918038Z`.

Upload response (backward compatible; `uploaded` is unchanged):
```json
{"uploaded": ["a.pdf"], "failed": [], "job_id": "...", "job_status": "succeeded",
 "documents": [{"filename": "a.pdf", "outcome": "created", "status": "succeeded",
                "document_id": "...", "document_version_id": "...", "version_number": 1}]}
```
If every file in a request fails, the response is 400 (bad file) or 502 (server-side failure,
e.g. embeddings) and includes `job_id`.

Upgrading to Phase 3
--------------------
Migration `0002` is additive (new tables and nullable / defaulted columns; no table rebuilds, no
data changes). Existing documents become `unclassified` and keep their flat chunks until
`cli rechunk`; the starter taxonomy is seeded on the next start. `python -m smartdocs_ai.cli migrate`
(or `AUTO_MIGRATE=true`) applies it.

Upgrading to Phase 4
--------------------
Migration `0003` is additive (accounts, memberships, grants, overrides, sessions, query log; two
nullable columns). After upgrading, **create the first tenant admin** (see Setup) - without an account
nobody can sign in. Documents keep their classification; until members are given domain grants (or
all-domains access) they see no documents, by design. To re-chunk existing documents with the enriched
chunking below, run `python -m smartdocs_ai.cli rechunk` (each keeps serving until the new chunks verify).

Chunk enrichment and answer context
-----------------------------------
- **PDF cleanup** (`PDF_TEXT_CLEANUP=true`): repeated running headers/footers and page numbers are
  removed, dot leaders collapsed, hyphenated and soft-wrapped lines joined, `\ufffd` apostrophes repaired.
  Chapter running heads become section context.
- **Section titles** for non-Markdown text from a deterministic heading detector (numbered or title-case
  stand-alone lines), falling back to the page's running head.
- **Tiny passages** below `CHILD_MIN_TOKENS` (60) are merged into a neighbour (page range recorded).
- **Contextual embeddings** (`CONTEXTUAL_EMBEDDINGS=true`): each passage is embedded as
  "document title — section" + text; the stored passage text stays canonical. The document title comes
  from PDF metadata, the first heading, or the filename (`document_versions.title`).
- **Answer context** (`ANSWER_CONTEXT=parent`): each retrieved passage is expanded to its section when
  the section is at most `PARENT_CONTEXT_MAX_TOKENS` (1000) tokens, otherwise to the passage and its
  neighbours; passages of one section become one excerpt. `child` keeps passage-only context.
- **Knowledge areas**: `/ask` reports the domains named in the question (name/alias match, no model),
  the domains of the documents the answer used, and accepts `domain_id` to search one area (and its
  subdomains) only. Both are limited to the domains the user may see.

Known limitations (Phase 4)
---------------------------
- Local accounts only: no SSO, no MFA, no e-mail verification or self-service password reset (admins reset
  passwords; accounts shared with other workspaces can only be changed by their owner).
- Login throttling is in memory (per API process); sessions are server-side rows in SQL.
- In `domain` mode, members without grants see nothing until an admin grants domains; there is no
  "request access" flow. In `owner` mode there is no sharing between members other than through an admin.
- Large permission sets are passed to the vector search as a document-ID list (fine for thousands of
  documents; a metadata-level filter would scale further).
- Tenant-level analytics (counts) for all-domains knowledge managers include documents explicitly denied to them.
- No automatic classification: documents start `unclassified` and are classified in the UI or API
  (`source` records where an assignment came from). Uploads cannot carry a classification yet.
- Retrieval is still dense-only (no hybrid search or reranking); knowledge-area detection is lexical
  (names and aliases), so it does not catch synonyms that are not configured as aliases.
- PDF cleanup and heading detection are heuristics; unusual layouts (multi-column, scanned) can still
  produce imperfect passages.
- Custom metadata values are stored in SQL only (not copied into vector metadata).
- Token sizes are approximate; a parent that is a single very long unbroken block can exceed its size.
- Taxonomy edits are not versioned beyond the audit log (no undo).

Upgrading from Phase 0.1
------------------------
Phase 0.1 indexed into Chroma collection `smartdocs_chunks_v1` with no SQL records, and pre-0.1
used collection `langchain` under `vector_store/`. Neither is read or modified. To bring old uploads
into the new system, import their source files (read-only; duplicates are skipped, so re-running is safe):
```powershell
python -m smartdocs_ai.cli import-files data
```

Docker
------
```bash
docker build -t smartdocs-ai .
docker run -p 8000:8000 --env-file .env -v "%cd%\storage:/app/storage" -v "%cd%\data:/app/data" smartdocs-ai
```
