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
  and audit events, plus each version's stored extraction (pages and detected structure). SQLite by
  default, PostgreSQL supported (the full test suite runs on both); SQLAlchemy 2 + Alembic.
- **Chroma (retrieval index)**: one collection per index version (`smartdocs_chunks_v2`), bound to
  one embedding model. Every vector is a child chunk with an explicit, deterministic ID and a matching
  SQL row; its metadata carries the document's taxonomy references (IDs only). Retrieval results are
  hydrated from SQL, so only live, current, verified chunks are ever cited. Embedded by default; a
  Chroma server (`chroma run`) when the API and a worker run as separate processes.
- **Ingestion worker** (`python -m smartdocs_ai.worker`): processes queued uploads. The database is
  the queue; no broker.

```
smartdocs_ai/
  main.py            FastAPI app and endpoints
  config.py          Settings from environment / .env
  principal.py       Who is calling and what their role allows (single-workspace: configured)
  db/                SQLAlchemy models, session, Alembic helpers
  migrations/        Alembic migration scripts
  ingestion.py       Upload / version / reindex / retry / delete pipeline, job queue (claim, lease, retry)
  worker.py          Background ingestion worker (python -m smartdocs_ai.worker)
  chunking.py        Parent-child (default) and flat chunking, stable chunk IDs
  taxonomy.py        Knowledge domains, starter templates, document types, metadata fields
  classification.py  Document classification, provenance, in-place vector metadata sync
  rag_pipeline.py    Parsing, adaptive retrieval (dense / BM25 / RRF), grounded answer generation
  hybrid.py          BM25 index cache, query router, reciprocal rank fusion
  orchestration.py   Intent detection, clarification, evidence check, GraphRAG hand-off
  graph.py           Knowledge graph: evidence-backed entity/relation extraction, NetworkX traversal
  health.py          Service topology: live probes and recorded activity per component
  evaluation.py      Retrieval evaluation runs (eval_dataset.py, eval_metrics.py)
  embedding.py       Batched embedding with retries and honest accounting
  vector_store.py    Chroma collection wrapper (explicit IDs, verification, metadata patches)
  queries.py         Read-side queries: documents, chunks, jobs, metrics, index stats
  schemas.py         Pydantic request / response models
  uploads.py         Filename sanitising, upload validation, safe storage
  cli.py             migrate / status / import-files / recover / rechunk / copy-database / build-graph /
                     purge-temporary / evaluate / create-tenant / create-user / set-password
frontend/            React + TypeScript web app (Vite, Tailwind CSS, shadcn/ui, React Router, TanStack Query)
  src/lib/api/       Typed API client; schema.d.ts is generated from the backend's OpenAPI spec
  src/features/      Overview, Ask, History, Documents, Pipeline, System health, Evaluation, Taxonomy,
                     Members, Settings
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
Normal setup (`INGESTION_MODE=worker`, as in `.env.example`): uploads return immediately and a
background worker processes them; the web app shows each file's stage live. The worker is a separate
process, so the vector index is a Chroma server both processes share (measured: an embedded Chroma
index in one process does not see vectors another process writes, and its searches fail). With
`INGESTION_MODE=worker`, `CHROMA_HOST=localhost`, `CHROMA_PORT=8001` in `.env`:
```powershell
chroma run --path storage/chroma --port 8001           # vector index server (same data as the embedded index)
uvicorn smartdocs_ai.main:app --reload --port 8000     # API: stores files, queues jobs (applies migrations if AUTO_MIGRATE=true)
python -m smartdocs_ai.worker                          # worker: parse -> ... -> verify (run several if you like)
cd frontend; npm run dev                               # web app on http://localhost:5173
python -m smartdocs_ai.cli status                      # DB revision + SQL/Chroma consistency check
```
`python -m smartdocs_ai.worker --once` processes a single job and exits.

One process instead (`INGESTION_MODE=inline`, and no `CHROMA_HOST`): uploads are indexed inside the
request, with an embedded Chroma index; only the API and the web app run. When `INGESTION_MODE` is
not set, it is `worker` if `CHROMA_HOST` is set and `inline` otherwise. The API logs an error at
startup if it is set to `worker` without `CHROMA_HOST`, since no worker could process its queue.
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
`DATABASE_URL` selects the database (default `sqlite:///storage/smartdocs.db`). PostgreSQL:
`DATABASE_URL=postgresql+psycopg://user:password@localhost:5432/smartdocs` (driver included). It is
recommended with a worker (two processes writing one SQLite file works through WAL and busy
timeouts, but PostgreSQL is built for it). Move existing data into an empty PostgreSQL database:
```powershell
python -m smartdocs_ai.cli copy-database --target postgresql+psycopg://user:password@localhost:5432/smartdocs
```
The source must be at the current revision; the target is migrated first, must be empty, is filled
in one transaction, and every table's row count is compared afterwards. Chroma and stored files are
unchanged (chunk IDs are copied as they are). Run the test suite against PostgreSQL with
`SMARTDOCS_TEST_POSTGRES_URL=postgresql+psycopg://user@localhost:5432/postgres pytest` (each test
creates and drops its own database).

Ingestion model
---------------
- A **document** is identified by its filename within a tenant. Uploading the same filename with
  new content creates a new **version**; the previous version keeps serving until the new one is
  fully indexed, then its vectors are retired.
- Identical content (SHA-256) that is already indexed is reported as a **duplicate** and not
  re-embedded, even under a different filename.
- Each upload runs as an **ingestion job**. Each file passes through recorded stages:
  `store → parse → chunk → persist_chunks → embed → index → verify`. Every vector write is
  verified by reading the IDs back from Chroma. `store` happens in the upload request; the job is
  then `queued` (it is `receiving` while files are still being stored, so no worker can start it early).
- **Workers** claim a queued job with a conditional UPDATE (exactly one wins, on SQLite and
  PostgreSQL) and hold a lease (`WORKER_LEASE_SECONDS`, default 120) that a background thread
  renews every third of the lease, so no single step (a large PDF, a slow model call) is limited by
  it. If a worker dies, its lease expires and another worker takes the job over; a worker that finds
  its job was taken over (its lease lapsed, e.g. during a database outage) stops without writing
  anything more for it. A job that kills its worker on every attempt is stopped (`interrupted`)
  instead of looping.
- **Retries**: transient failures (embedding provider, vector index) are retried automatically
  (`INGESTION_MAX_ATTEMPTS`, default 3, with doubling backoff from `INGESTION_RETRY_BACKOFF_SECONDS`).
  Permanent ones (corrupt file, no text) are not. A retry **resumes**: the stored extraction is
  reused (no re-parsing) and vectors already written and verified are not embedded again.
- A batch can **partially fail**: good files are indexed, failed ones are recorded with an error
  code, and failed or interrupted jobs can be retried manually. In inline mode, jobs left running by
  a crash are marked `interrupted` at the next startup; in worker mode the API leaves the queue alone.
- Job metrics (documents, pages, characters, chunks, embedding attempts / successes / failures,
  vectors written / verified, model, dimensions, duration, retries) are computed from persisted
  rows when the job finishes.

Parent-child chunking
---------------------
A document version is chunked like a notebook: **parent chunks** are the document's sections,
**child chunks** are passages (≈ 400 tokens, 50 tokens overlap) inside one parent.

- Parents follow the headings found in the text (Markdown `#` headings; for PDFs and plain text,
  stand-alone heading lines, levels from numbering such as `2.3.1`). A section longer than
  `PARENT_CHUNK_TOKENS` is split into several parents that keep its heading; a heading with almost
  no text under it joins the next section. Without detectable headings, parents are size-bounded.
- Every parent and child records its heading path (`section_path`, e.g. `["2. Planning", "2.3 Roles"]`).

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
| Analytics (Overview, System health, Evaluation, metrics) | yes | with all-domains access | - |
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
| POST | `/add_docs` | Upload files (multipart `files`; optional `primary_domain_id`, `subdomain_id`; `temporary=true` for a temporary upload) |
| GET | `/ask?query=&k=[&document_id=&domain_id=]` | Answer from the documents the user may read, with sources, intent, clarification, evidence check, graph facts, knowledge areas and a trace |
| GET | `/system/topology` | Live health of every component and the ingestion / query data flows (analytics) |
| GET / POST | `/evaluations`, `/evaluations/{id}`, `/evaluations/datasets` | Retrieval evaluation runs and datasets (analytics) |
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
| DELETE | `/documents/{id}` | Delete vectors, chunks, extracted text, graph evidence and files (keeps a tombstone and audit record) |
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

Retrieval, orchestration and GraphRAG
-------------------------------------
- **Adaptive hybrid retrieval** (`RETRIEVAL_STRATEGY=adaptive`, the default; or `semantic`,
  `keyword`, `hybrid`): a deterministic router sends identifier-like questions (codes, file names,
  quoted phrases) to BM25, multi-part questions to dense + BM25 fused with reciprocal rank fusion
  (k = 60), and everything else to dense search. A keyword search that matches nothing falls back to
  dense. The BM25 index is built in memory per workspace and rebuilt when the served chunks change.
  Authorization is applied to both searches and again when candidates are hydrated from SQL.
- **Query orchestration** (no model calls): questions are classified as factual, identifier,
  summary, comparison, relationship, ambiguous or out of scope. Ambiguous questions get a
  clarification (e.g. which document) instead of a guess. An evidence check refuses to answer when the
  passages do not cover the question (`EVIDENCE_MIN_TERM_COVERAGE`, `EVIDENCE_MAX_DISTANCE`).
  Every answer cites numbered excerpts; citations point at documents the user may read.
- **GraphRAG**: ingestion extracts entities (applications, systems, technologies, organizations, APIs,
  policies, processes) and relations (depends on, integrates with, manages, uses, belongs to, ...)
  sentence by sentence, **only when a sentence states the relation explicitly** (negations are
  skipped). Each relation keeps the document, page, passage and exact sentence that state it.
  Entities are resolved across documents by normalised name and defined abbreviations
  ("Site Reliability Engineering (SRE)"). For relationship questions, or questions naming two or
  more known entities, the graph the user may read is loaded into NetworkX and the shortest paths
  (up to 3 hops) between the named entities become facts given to the model with the excerpts that
  state them. With no path, the question falls back to hybrid retrieval. Existing documents get graph
  data when re-indexed or with `python -m smartdocs_ai.cli build-graph`.
- **Retrieval evaluation** (Evaluation page, `cli evaluate`): labelled datasets in
  `evaluation/datasets/` are run through retrieval only and scored. The bundled seed dataset is a
  small, preliminary smoke test, not a benchmark.

System health
-------------
The **System health** page (analytics permission) draws the ingestion and query pipelines as a live
service topology. Every component's status comes from runtime evidence, refreshed every 15 seconds:
live probes (`SELECT 1` and the schema revision, Chroma counts and SQL/Chroma consistency, an
embedding of a short text, Ollama's model list, BM25/RRF/NetworkX self-tests) and the last 24 hours
of recorded activity (ingestion stages, question logs and their traces, job leases, worker
heartbeats). Statuses: healthy, degraded (recent failures), failed (probe failed or last use failed),
idle (nothing recent to judge) and inactive (optional component switched off or unused). A failed
question records the component it failed in, so the right box turns red. Select a component for its
checks, dependencies and recent errors; the SQL-vs-Chroma full verification is in the Chroma panel.
Hosted LLM / embedding providers are not probed (each call is billed).

Temporary uploads
-----------------
Tick **Temporary: delete when I sign out** in the upload dialog (API: `temporary=true`). A temporary
document belongs to the sign-in session that uploaded it: when that session ends it is purged with
its stored file, extracted text, parent and child chunks, graph evidence and Chroma vectors, and its
rows are removed. Sign-out purges at once; sessions that end otherwise (expiry, idle timeout,
revocation) are swept at the next sign-in, every 5 minutes by a running worker, or with
`python -m smartdocs_ai.cli purge-temporary`. Only documents of that session are touched:
permanent documents, other sessions of the same user and other users are never affected.
Temporary uploads use their own filename namespace (they never become a new version of a permanent
document) and are never matched as duplicates of other sessions' uploads. A document still being
processed when its session ends is purged by the next sweep once it settles.

Known limitations
-----------------
- Local accounts only: no SSO, no MFA, no e-mail verification or self-service password reset (admins reset
  passwords; accounts shared with other workspaces can only be changed by their owner).
- Login throttling is in memory (per API process); sessions are server-side rows in SQL.
- In `domain` mode, members without grants see nothing until an admin grants domains; there is no
  "request access" flow. In `owner` mode there is no sharing between members other than through an admin.
- Large permission sets are passed to the vector search as a document-ID list (fine for thousands of
  documents; a metadata-level filter would scale further).
- Tenant-level analytics (counts) for all-domains knowledge managers include documents explicitly denied to them.
- No automatic classification: documents start `unclassified` (or with the domain chosen at upload)
  and are classified in the UI or API (`source` records where an assignment came from).
- No reranking model; query routing, intent detection and knowledge-area detection are lexical rules
  (names and aliases), so they do not catch synonyms that are not configured as aliases.
- GraphRAG extraction is rule-based and favours precision over recall: relations need an explicit
  verb phrase between two named things in one sentence; pronouns and implied relations are missed.
- Query history keeps answers and source file names after a document (including a temporary one)
  is deleted; the documents' text, chunks and vectors are gone.
- Index statistics (sidebar card, System health) list a workspace's vector IDs from Chroma on each
  refresh: fine for tens of thousands of vectors, slower beyond that.
- The retrieval evaluation seed dataset is small and preliminary; there is no labelled benchmark of
  the user's own corpus.
- PDF cleanup and heading detection are heuristics; unusual layouts (multi-column, scanned) can still
  produce imperfect passages.
- Custom metadata values are stored in SQL only (not copied into vector metadata).
- Token sizes are approximate; a parent that is a single very long unbroken block can exceed its size.
- Taxonomy edits are not versioned beyond the audit log (no undo).

Hosting (Render + Vercel)
------------------------
- **Backend on Render**: `render.yaml` is a Blueprint (New > Blueprint, pick this repository). It
  installs `requirements-render.txt` (no local embedding model) and uses OpenAI for answers and
  embeddings. When creating it, enter `OPENAI_API_KEY`, `BOOTSTRAP_ADMIN_EMAIL` and
  `BOOTSTRAP_ADMIN_PASSWORD` (at least 10 characters). On the free plan there is no persistent disk:
  documents, chats and accounts other than the bootstrap admin are wiped on every restart or deploy,
  and the service sleeps when idle (the first request takes about a minute).
- **Frontend on Vercel**: import the repository with Root Directory `frontend`. `frontend/vercel.json`
  proxies `/api/*` to `https://smartdocs-api.onrender.com`, so the app and the API share one origin
  and the session cookie works without CORS. If Render gives the service a different URL, change it
  there. Requests pass through Vercel's proxy, which limits request size (large uploads may fail).

Upgrading to the current version
--------------------------------
Migrations `0006` (evaluation runs), `0007` (knowledge graph), `0008` (worker heartbeats) and `0009`
(temporary documents) are additive: new tables and one nullable column, no table rebuilds. They run
automatically with `AUTO_MIGRATE=true`, or with `python -m smartdocs_ai.cli migrate`. Run
`python -m smartdocs_ai.cli build-graph` once to extract the knowledge graph of existing documents.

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
