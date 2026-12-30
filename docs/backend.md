# Backend guide

Technical reference for Neo's Python backend: how it is laid out, how a request becomes a
response, how data is stored, and how each major subsystem works. For installation see
[setup.md](setup.md); for the browser app see [frontend.md](frontend.md).

## Contents

1. [Stack and layout](#stack-and-layout)
2. [Process lifecycle](#process-lifecycle)
3. [Configuration](#configuration)
4. [Request pipeline and security](#request-pipeline-and-security)
5. [Profiles and storage](#profiles-and-storage)
6. [Database conventions](#database-conventions)
7. [API surface](#api-surface)
8. [Chat](#chat)
9. [Memory](#memory)
10. [Routing, web search and live data](#routing-web-search-and-live-data)
11. [Research Mode](#research-mode)
12. [Agent Mode](#agent-mode)
13. [Workspaces, repositories and tooling](#workspaces-repositories-and-tooling)
14. [Isolation and external agents](#isolation-and-external-agents)
15. [Built-in engine](#built-in-engine)
16. [Connectors and connected accounts](#connectors-and-connected-accounts)
17. [Other subsystems](#other-subsystems)
18. [CLI and TUI](#cli-and-tui)
19. [Operations](#operations)
20. [Conventions for contributors](#conventions-for-contributors)

---

## Stack and layout

- **Python 3.12**, **FastAPI** + **uvicorn**, **SQLAlchemy 2** (ORM for core models) with raw
  `sqlite3` in many service stores, **pydantic v2 / pydantic-settings**.
- **SQLite** everywhere (WAL mode), including the vector indexes used for memory recall.
- **LLMs:** Ollama by default; OpenAI-compatible endpoints supported. Embeddings default to
  `nomic-embed-text`.
- Packaging: `pyproject.toml`; entry points `neo` (CLI) and `python -m app.runtime` (server).
- Lint: `ruff` (line length 100, rules E, F, I, UP, B).

```text
app/
  main.py            App factory, middleware, router registration, startup recovery
  runtime.py         `python -m app.runtime` -> uvicorn with host/port from settings
  core/              Settings, path-safety primitives, identifiers, text IO, SQLite backup
  db/                SQLAlchemy base, engine/session factory, schema upgrade helpers
  models/            ORM models: chat, memory, projects, enums, mixins
  schemas/           Pydantic request/response schemas shared by routes
  repositories/      Owner-bound persistence (memory, app store)
  api/routes/        One module per feature area (~48), each exposing `router`
  services/          All business logic, one package/module per feature
  cli/               `neo` command, HTTP client, formatters, and a text TUI
  static/            (built frontend, copied here by the Docker image)
```

The architectural rule: **routes are thin; services own behaviour.** A route parses the request,
calls a service, and shapes the response. Persistence conventions differ per service (see
[Database conventions](#database-conventions)).

## Process lifecycle

`app.main:create_app()` builds the FastAPI app at import time (`app = create_app()`):

0. Takes the data directory's server lock (`core/server_lock.py`, `neo-server.lock`): one
   server process per data directory, released by the operating system when the process ends.
   A second process refuses to start before it can run the recovery below against live work.
   Process-local state (guest sessions, the turn queue, live streams, calendar proposal
   decisions) relies on this.
1. Registers CORS and the security middleware stack.
2. Includes every router under `/api` (the `web` router is mounted both at `/` and `/api`).
3. Runs **every feature's `initialize_*_tables()`** against the base database. Tables are
   created idempotently (`CREATE TABLE IF NOT EXISTS` / `create_all`), and additive columns are
   patched in with `ALTER TABLE` helpers (e.g. `ensure_chat_columns`).
4. Seeds built-ins (`AgentDefinitionService.seed_builtins`, `EvaluationService.seed_builtins`,
   `LLMRegistryService.ensure_defaults`).
5. **Crash recovery:** `recover_interrupted_research_jobs`, `recover_interrupted_runs`
   (isolation), `recover_interrupted_sessions` (agent runs left `running`), and
   `delete_chatless_sessions`.
6. Starts the reminder sweep thread and (if SearXNG is the provider) warms the embedded SearXNG on
   a daemon thread.
7. On shutdown, deletes temporary guest profiles.
8. If `NEO_FRONTEND_DIR` contains `index.html`, mounts `/assets` and serves the SPA for any
   non-`/api` path, with `no-store` headers. Legacy service workers are retired by serving a
   self-unregistering worker at `/sw.js` and `/service-worker.js`.

Because each profile has its own database, feature tables are also created **per profile on first
use**, so a profile opened by an old session cookie picks up tables added by a newer build.

There is no auto-reload. Restart after code changes.

## Configuration

All settings live in `app/core/config.py` as a pydantic-settings `Settings` class.

- Env prefix `NEO_`, optional `.env` file, unknown keys ignored.
- Several fields accept **extra aliases** (e.g. `OLLAMA_BASE_URL`, `SEARCH_PROVIDER`,
  `TAVILY_API_KEY`); check the field's `validation_alias`.
- `get_settings()` is **profile-aware**: inside a profile context it returns a copy whose
  `database_url`, `data_dir`, workspace/gallery/skills/LLM-config paths point at that profile's
  storage. Outside a session it returns the base settings. `get_base_settings()` always returns
  process-wide settings. `get_settings.cache_clear()` resets the cache (used by the CLI and tests).
- Setting `NEO_DATA_DIR` derives `database_url`, `workspace_files_dir`, `gallery_thumbnails_dir`,
  `workspace_repos_dir`, `skills_dir` and `llm_config_path` unless those are set explicitly.
- Managed workspace copies live in a **separate code-only root** (`<data>/workspaces/<profile>`),
  deliberately outside profile private storage, because private storage is denied to agents
  wholesale.

Main setting groups (see the file for the full, commented list):

| Group | Examples |
|---|---|
| Server | `host`, `port`, `dev_cors_enabled`, `trusted_hosts`, `frontend_dir` |
| Storage | `data_dir`, `database_url`, `workspace_*_dir`, `skills_dir` |
| Models | `llm_provider`, `ollama_url`, `default_model`/`chat_model`, `openai_compat_*`, `chat_*` token budgets, `max_concurrent_turns` |
| Memory | `memory_*` (extraction, recall caps, worker leases/retries, embedding model, alert thresholds) |
| Search / web | `web_search_provider`, `web_search_fallback_providers`, `searxng_*`, provider API keys, `web_fetch_*`, `research_*` |
| Workspaces | `workspace_live_roots`, `workspace_host_root`, repo/file size caps |
| Gallery / vision | `gallery_*`, `vision_model` |
| Voice | `voice_*` |
| Integrations | `google_oauth_*`, `connector_master_key[_file]`, `integration_oauth_redirect_uri` |
| External agents | `external_agents_enabled`, `*_bin`, timeouts, concurrency, `external_agent_allow_unsafe` |

## Request pipeline and security

Middleware (outermost first, i.e. in execution order):

1. **TrustedHostMiddleware**: only loopback names and `NEO_TRUSTED_HOSTS` are accepted;
   others get `400 untrusted_host`. Exact-match on the host, not a suffix, to stop
   `127.0.0.1.evil.com`. Defends against DNS rebinding.
2. **OriginGuardMiddleware**: for non-safe methods on `/api` and `/web`, a present `Origin`
   must equal the request's own origin (or a dev origin when `dev_cors_enabled`); cross-site
   writes without `Origin` are rejected (`403 origin_required`).
3. **CsrfGuardMiddleware**: browser writes (those carrying `Origin`/`Sec-Fetch-Site`) with a
   session cookie must send an `X-Neo-Csrf` header matching the `neo_csrf` cookie
   (double-submit, constant-time compare). Native API clients that send neither header are exempt.
4. **NoStoreMiddleware**: every `/api` and `/web` response gets `Cache-Control: no-store`;
   HTML responses get a strict CSP (`default-src 'self'`, no inline scripts, no framing).
5. **ProfileSessionMiddleware**: resolves the session cookie to a profile (in a threadpool),
   returns `401 authenticated_profile_required` for protected paths with no session, issues the
   CSRF cookie on first GET, then runs the rest of the request **inside
   `profile_database(profile_id)`**, which sets context variables so every `get_settings()` and
   `SessionLocal()` call inside the request resolves to that profile's storage.
6. CORS (only enabled for dev origins).

Public (no session) paths: `/api/account-profiles/*` (profile picker) and `/api/health/*`, plus
the SPA shell and `/assets`. **Everything else under `/api` and `/web` requires a session.**
Authentication is enforced centrally so a new router cannot ship unprotected by omission.

Other security properties:

- Passwords: PBKDF2 (390k iterations); 5 failed unlocks trigger an exponentially growing
  lockout (15 s up to 15 min). Sessions expire after 14 idle / 90 absolute days.
- Secrets: connector credentials and OAuth tokens are sealed with AES-GCM, bound to
  profile and record, and never returned by read APIs.
- Path safety (`app/core/paths.py`): all containment checks go through one cross-platform
  implementation that handles case-insensitive filesystems, Windows drive-relative paths, UNC
  paths, reserved device names and junctions/symlinks.
- Redaction helpers exist in several services (`*/redaction.py`) so stored audit data excludes
  secrets.

## Profiles and storage

A **profile** is a local account. The registry (`<profiles root>/registry.db`) stores only
public metadata, password hashes and session tokens. Each non-guest profile gets:

- its own SQLite database,
- its own directory for uploaded files, gallery thumbnails, skills and `neo_llms.json`,
- its own memory key material.

Guest profiles are temporary and removed on session end or shutdown.

Where the profiles root lives (`profile_accounts._root`):

1. `<NEO_DATA_DIR>/profiles` if `data_dir` is set;
2. else beside the SQLite file named by `database_url` (`<db dir>/profiles`), anchored to the
   **install directory**, not the working directory (starting Neo from another folder must not
   create a second set of databases);
3. else `<install>/data/profiles`.

`profile_database(profile_id)` is a context manager that sets the `active_profile_database_url`
and `active_profile_storage_dir` context variables. Background threads that outlive a request
must re-enter it (or capture the profile) to touch the right database.

## Database conventions

- Engine/session factory: `app/db/session.py`. `SessionLocal()` is profile-aware: it resolves the
  current profile's URL, caching one engine/sessionmaker per URL behind a lock.
- SQLite is configured with `journal_mode=WAL`, `busy_timeout=30000`, `foreign_keys=ON`.
- **No Alembic.** Schema evolves by additive, idempotent changes:
  `Base.metadata.create_all`, `ensure_*_columns()` helpers using `ALTER TABLE ... ADD COLUMN`,
  and per-service `initialize_*_tables()`.
  Heavier features (notes, memory) use versioned, backed-up migration ledgers
  (`services/notes/migrations.py`, `db/memory_migrations.py`).
- Two persistence styles coexist:
  - ORM models (`models/`) with `Session` for chat, projects and memory.
  - Service-local stores (`services/*/store.py`) using raw `sqlite3` with one connection per
    call. This is intentional for worker threads, which should not share a request-scoped session.
- Every row is **owner-bound** (profile / owner UUID). The registry validates owner-profile pairs.
- `app/core/sqlite_backup.py` provides consistent online backups used before risky migrations.

## API surface

All routes are under `/api` (e.g. `GET /api/chats`). Each file in `app/api/routes/` maps to a
feature. The OpenAPI schema is served at `/api/openapi.json` to signed-in sessions (also
reachable through the proxy in dev). FastAPI's `/docs` and `/redoc` pages are off, because
Neo's CSP blocks the CDN and inline scripts they need.

| Area | Route module(s) |
|---|---|
| Accounts / session | `accounts` (`/account-profiles`), `security` |
| Chat | `chat` (chats, generations, events, fork, compact, projects, config) |
| Memory | `memory`, `memory_health`, `memory_retrieval`, `context_memory` |
| Search / research | `search`, `web`, `web_search`, `research` |
| Agent Mode | `agent_sessions`, `agent_framework`, `external_agents`, `skills`, `rules` |
| Workspaces & code | `workspaces`, `files`, `repos`, `code_index`, `symbols`, `lsp`, `patches`, `git`, `github`, `test_runner`, `command_sandbox` |
| Productivity | `notes`, `tasks`, `calendar`, `projects`, `gallery` |
| Models | `llms`, `llm_registry`, `local_models`, `model_compare`, `provider_runtime`, `evaluation` |
| Connectors | `integrations` (connected accounts), `integration` (status) |
| Preferences | `appearance`, `keybindings`, `sidebar_nav`, `voice` |
| Portability | `bundles`, `continuity` |
| Health | `health` (`/health`, `/health/live`, `/health/ready`) |

## Chat

Files: `api/routes/chat.py`, `services/chat.py` (`NeoChatService`), `services/chat_events.py`,
`services/chat_intent.py`, `services/chat_prefs.py`, `models/chat.py`.

**Data model:** `Chat` (title, pin, archive, project, workspace/repo, agent mode, effort,
executor, disabled tools, skill overrides) -> `ChatMessage` (role, content, thinking, token
counts, duration, provider/model, response kind, trace id, metadata) plus generation rows for
background work.

**Sending a message** is a *generation*: `POST /chats/{id}/generations` starts a background
worker and returns immediately. Key guarantees:

- **Idempotency:** the client supplies a request id; a retry returns the existing turn rather
  than creating a duplicate user row.
- **Leases and fencing:** a worker holds an expiring lease and writes with a fence, so a stale
  worker (after a restart or takeover) cannot write into the transcript.
- **One assistant row per generation**, linked to the generation, so retries and refreshes
  cannot duplicate replies.
- **Live log:** every producer appends to one per-chat NDJSON event log
  (`services/chat_events.py`), tailed by `GET /chats/{id}/events` (and `GET /chat-events` across
  chats). Plain replies and agent runs share one event vocabulary (`agent_core/events.py`:
  `chunk`, `thinking`, `run.status`, `run.completed`, ...). The browser keeps one reconnecting
  reader instead of polling.
- Other operations: stream (`/messages/stream`), edit/rerun a message, fork, compact (summarise
  history), archive, delete, and per-chat tool listing.

**Effort:** a chat has an effort level (`low` default, up to high). Low uses the non-reasoning
path; High always reasons. Routing is shared with the model registry, and budgets
(`chat_num_predict`, thinking headroom) are settings.

**Turn construction** (`NeoChatService`): classify intent (`chat_intent`, `search/intent`), build
context (history turns, rules, memory selection, gallery matches, images for vision models),
route to a handler (conversation, memory command, live data, web research, connector call, or
agent), call the model, persist the reply with metadata, then run **post-response memory
extraction** in the background.

### Documents in a chat

Package: `services/documents/`. A file added to a chat is a workspace file (`POST /files/upload`);
the message names it in `file_ids`. The text never travels inside the message.

- **Reading** (`reading.py`, `formats.py`, `ocr.py`) starts at the upload, on one background thread
  per process. The file's `metadata.reading` is `waiting`, `read` or `failed` (`problem` says why, in
  words for a person); `GET /files/{id}` carries `progress`. PDF text comes from `pypdf`, Office and
  OpenDocument files from their XML. Pages without text are scans: macOS (Vision) and Windows
  (`Windows.Media.Ocr`) read them through a script in `data/`, other systems with `tesseract` where
  it is installed. Nothing is downloaded and nothing leaves the computer for this.
- **What the AI gets** (`chat.py`, `passages.py`): documents up to 12,000 characters go whole, once, and
  stay part of their message, so a local model's prompt cache keeps them. Of longer ones only the
  passages that fit the question (BM25, no model call), chosen anew each time. Asked about the whole
  of a long one, Neo reads it part by part first and keeps its notes with the file. `room_for` sets the
  limit from the model's window and, for a local model, from how fast it was seen to read.
- **Later messages** use the documents again when they are about them (`concerned`). A message about
  something else goes the usual way.
- The answer's `metadata.documents` says which pages it was given. The page shows that under it.
- Pictures attached to a chat are read the same way, so a model without vision still gets their text.
  A model's own transcript (`gallery/describe.py`) is used where the computer cannot read them.

Changes must be committed before another connection writes (a sighting of a picture, the text of a
document): SQLite would keep the second one waiting for its whole busy timeout.

## Memory

Files: `services/memory/` (~39 modules), `memory_chat.py`, `memory_retrieval/`,
`models/memory.py`, `repositories/memory.py`.

Neo's personal memory is a **canonical, typed, owner-bound store** with derived indexes. It is
built in phases whose names appear in module docstrings:

| Phase | What | Key modules |
|---|---|---|
| 0 | Product policy and taxonomy (profile facts, education, preferences, goals, projects, events, current activities, general) | `policy`, `taxonomy`, `versions` |
| 2 | Mutation kernel: sole transactional coordinator for state transitions | `mutations`, `planner`, `normalization`, `tombstones`, `idempotency` |
| 3 | Adapters: every write (chat, UI, import) ends at one coordinator | `adapters`, `coordinator`, `contracts`, `source_changes` |
| 4 | Extraction: bounded model extraction with exact span grounding | `extraction*`, `grounding`, `preparser`, `model_schema` |
| 5 | Recall: canonical, owner-bound retrieval | `recall`, `queries`, `prompt` |
| 6 | Derived indexes: FTS and vector, reconstructible | `indexes`, `outbox`, `maintenance`, `metrics` |

Behaviours worth knowing:

- **Provenance and supersession:** a memory records its source messages; new facts supersede
  old ones rather than overwrite them. Replacing a source is reversible during an edit.
- **Tombstones:** forgetting a memory leaves a durable tombstone so later extraction does not
  resurrect it. Deleting a chat only detaches it as a source: what was learned from it stays until
  the person forgets it.
- **The person's choices** (`choices`): on or off, how new memories are saved, and whether online
  models and coding apps may see any. Both of those start off and are enforced where a request
  leaves the computer (`outbound`), not where a prompt is built. A memory marked "only on this
  computer" is never sent, whatever the switches say.
- **Who reads a message for memories** (`factory`): a model on this computer when there is one,
  else the online model that was asked anyway, or, after a yes, the coding app that was asked
  (`coding_app_extraction`). The same grounding and policy checks follow every one of them.
  A message left unread when Neo stopped is read later on this computer or by the AI it was
  said to, never by another one.
- **Categories, pins and end dates** live beside the records (`shelf`). Pinned memories, at most
  eight short ones, go along with every message and take no room from what fits it. `keeping` does export, import and "forget everything".
- **Encryption:** memory payloads are encrypted per profile (`local_crypto`, `keyring*`). A key
  ring writes with the newest key and reads with all; `keyring_migration` does offline,
  backed-up rotation.
- **Derived state is disposable.** FTS and vector indexes are rebuilt from canonical rows by
  `maintenance`. An **outbox** with leases, retries and a dead-letter threshold keeps indexes
  in sync after commit; `memory_health` routes expose coverage, lag and dead letters, with
  alert thresholds in settings (`memory_alert_*`).
- **Nothing fits is an answer.** Words of any script count, function words don't (`words`), and a
  memory is close in meaning only if it is clearly closer to the question than neutral sentences
  are (`strangers`).
- **Recall** is hybrid (FTS + semantic + slot match + importance weights), capped by
  `memory_recall_max_records` / `_max_chars`, and untrusted memory text is serialised safely into
  prompts (`prompt.py`) with usage accounting of which IDs were actually used.
- **What counts as the user's words** (`statements.py`): only what was typed. Quotes, pasted
  text, code and attached files are never read as statements or wishes. A memory must have the
  user in it; facts about someone else alone are kept only when asked for ("remember that ...").
  A lasting one about somebody close ("my brother flies planes") waits for the user's yes,
  whatever they chose for the rest (`close_one`), also in the other languages it knows family
  words of. News, gossip, moods and somebody else's health do not.
- **Private ones stay here** (`shelf.private`): somebody's health, a home address and the numbers
  of accounts and papers, as far as `policy.classify_sensitivity` recognises them (English). An
  AI on this computer gets one that fits (`sensitive_reader`); one elsewhere never does, whatever
  the person allowed (`prompt.py` marks it, `outbound.py` takes it out).
- **Answer preferences** ("always give distances in km") are the only memories a model is asked
  to follow, and only in chat. They go along with each message (`_saved_preferences` in
  `chat.py`), one that the message asks to do differently is left out (`set_aside`), and
  anything about permissions, tools or security is refused. All other memories stay untrusted
  context.
- **Order** (`timeline.py`): messages are handled in the order they were sent, and a save that
  comes late never overrules what was said, edited or forgotten since. The chat shows "Saved to
  memory" only after the save (`GET /chats/{chat_id}/messages/{message_id}/memory`).
  A message that may tell Neo something asks the model not to claim a save (`_NO_CLAIM`).
- **Changes** (`extraction_coordinator.py`): a wish that picks another unit, language or length
  (`chooses_otherwise`) or says the opposite (`reverses`) replaces the old one, and "I don't
  work at the bakery any more" ends a saved job or home whatever slot it was filed under.
- Extraction and embeddings use Ollama by default; failures put the provider on cooldown
  (`memory_provider_cooldown_seconds`) instead of failing chat.
- Switches: `memory_enabled`, `memory_extraction_enabled`, `memory_incognito` (don't write),
  `memory_semantic_recall_enabled`, `memory_index_worker_enabled`.

`context_memory/` is separate: workspace-level context summaries with token budgets and
redaction for Agent Mode.

## Routing, web search and live data

Files: `services/search/` (current), `services/web_search/` (audit/store/planner), `web_fetch.py`,
`source_citations.py`, `current_time.py`.

- **Intent routing** (`search/intent.py`) decides whether a message is conversation, a personal
  declaration, an internal command, a live-data request, or needs web research. Routing is
  deliberately conservative.
- **Live data** (`search/live_data.py`): weather and forecasts via Open-Meteo, currency
  conversion via Frankfurter, and local date/time, none requiring web search.
- **Providers** (`search/providers.py`): `searxng` (embedded in-process; `searxng_embedded.py`
  imports `searx.webapp` as a WSGI app, nothing binds a port), `external_searxng`, `tavily`,
  `brave`, `serper`, `duckduckgo`, `bing_html`, with an ordered **fallback chain**, per-provider
  cooldown after failures, and an optional Wikipedia last resort. For a question about a single
  fact, Wikipedia is also asked beside Neo's own searches (`searxng`, `duckduckgo`, `bing_html`)
  and its first article on the subject is read as one more page. A search service you chose
  yourself is never supplemented. `WEB_SEARCH_WIKIPEDIA_FALLBACK=false` turns both off.
- **Pipeline:** query planning (`query_planner`) -> search -> relevance ranking (`ranking`) ->
  page fetch (`web_fetch`, with SSRF/DNS-rebinding protection in `tools/security.py`) ->
  content extraction (`content`) -> evidence assembly -> answer with validated citations
  (`citations`).
- **Fetching one page directly:** `POST /api/web/fetch` is the only endpoint. It runs the
  same disclosure check, address validation and per-redirect re-validation as the pipeline,
  and connects only to the addresses it validated.
- **Evidence integrity:** snippets are for discovery only. **Claims and citations require
  successfully fetched page content.** Dates in evidence are checked against today
  (`temporal.py`), including release-date safeguards. Provider attempts and evidence are
  persisted for audit.
- Limits (results, pages fetched, context tokens, timeouts, byte caps) are settings
  (`web_*`), with higher caps for high effort.

## Research Mode

Files: `services/research/` (~23 modules), routes in `api/routes/research.py`.

A longer-running, evidence-driven pipeline that runs as a **background job** persisted in SQLite
(`jobs.py`, `store.py`) and recovered on restart. Three depths: **quick**, **standard**, **deep**.
Modes differ in *how much effort* they spend (`policy.py`), not in verification or willingness
to answer; Quick leads with the best-supported answer.

Stages (`engine.py` coordinates):

1. **Plan** (`planner`): what must be established and what evidence would establish it.
2. **Retrieve** (`strategy`, `retrieval`): choose the next action, search, triage, fetch pages
   (parallel, with retries and timeouts).
3. **Extract** (`extraction`): chunk fetched pages, strip chrome, detect duplicates.
4. **Evidence gate** (`evidence`, `authority`): candidate selection, model judgement, then
   *deterministic* acceptance; provenance determines what each item can support.
5. **Evidence map** (`evidence_map`): one account of what the evidence establishes per target,
   including conflicts.
6. **Claims** (`claims`): the report may state only claims synthesised from accepted evidence ids.
7. **Verify** (`verify`): mandatory audit; nothing reaches the report without passing it.
8. **Stop** (`stopping`): halt when more research could not materially change the answer.
9. **Confidence and report** (`confidence`, `report`, `report_depth`): confidence derives from
   what the evidence map establishes, never from volume collected.

Model calls use structured JSON (`llm_json`); `capability.py` reads what the research route's model
can do from the model registry.

## Agent Mode

Files: `services/agent_core/` (loop, tools, permissions, journal), `agent_framework/`
(definitions, roles), `rules/`, `skills/`.

An **agent session** is a turn of a chat in which the model uses tools to work on a workspace.

- **Loop** (`loop.py`): prompt build (`prompt.py`) -> model call -> tool calls -> results ->
  repeat until the objective is met (`completion.py`) or a limit/approval stops it. Two transports
  for one contract (`tool_protocol.py`): native tool calling, and a parsed-text fallback.
- **Worker** (`worker.py`): runs sessions in the background with a lease, heartbeat and
  cancellation; turns exceptions into `run.failed`. External executors plug in at the same place.
- **Persistence** (`store.py`) and **events** (`events.py`) feed the shared chat event log.
- **Context** (`context.py`) keeps the transcript within the model's window.
- **Tools** (`agent_core/tools/`): files (read/list/glob/grep/write/edit/delete), shell and
  tests, checkpoints, delivery, calendar, gallery, knowledge (web, code intelligence, memory),
  skills, and an optional todo list. `registry.py` assembles the per-session set;
  `connectors.py` builds the per-chat toggle-annotated catalog; users can disable tools per chat.
- **Permissions** (`permissions.py`): one canonical resolver. It runs the existing primitives
  (step allowlist, tool permissions, role clamps, policy) first and only then applies the
  **PLAN / NORMAL / AUTO** overlay. A mode can only narrow what the primitives allow:
  PLAN never mutates, NORMAL asks before mutating, AUTO mutates inside the sandbox but still stops
  at hard-forbidden operations. Outcomes: `allow`, `ask`, `deny`, `propose`.
- **Approvals** (`approvals.py`): an approved tool call is frozen so it cannot be redirected.
- **Journal** (`journal.py`): every file a run touches is recorded *before* it is changed, so a
  whole run can be undone.
- **Skills:** installed instruction packs, toggled globally or per chat, loaded mid-run.
- **Rules:** user rules/profiles that shape behaviour, with a hard-forbidden safety floor.

## Workspaces, repositories and tooling

A folder can be attached two ways:

- **Live** (default): Neo indexes the folder in place; the agent edits real files. Allowed only
  under `NEO_WORKSPACE_LIVE_ROOTS` (in Docker: `/workspace`). All edits are journaled.
- **Managed:** Neo imports supported text files into a private copy (`repos/`), the agent edits
  the copy, and the user applies verified changes themselves (`agent_core/delivery.py`,
  `patch_apply`, `patches`). The user's files are never written directly.

Supporting services: `files/` (explicit workspace files and text extraction), `repos/`
(scanner, importer, size caps, folder-safety rules in `repos/safety.py`), `code_index/` and
`symbol_awareness/` (indexing and symbols), `lsp/` (language servers), `git/` (local
checkpoints) and `github/` (connection), `test_runner/` (allowlisted test execution),
`command_sandbox/` (policy-gated commands), `workspace_orchestration/` (plans, readiness,
blockers, timelines), `bundles/` and `continuity/` (portable export/import).

Folder-picker rules (`repos/safety.py`): the mount root is browse-only; broad folders (Desktop,
Documents, Downloads, Library, AppData, ...) are refused as destinations but remain browsable;
symlinks/junctions are refused; `..` cannot escape; system trees and `$HOME` stay refused. Line
endings are preserved when editing.

## Isolation and external agents

`services/isolation/` is the only way Neo launches anything that touches a user's workspace:
external coding CLIs, plus Neo's own git, command sandbox, test runner and language servers.

- A run names its workspace and what it owns; everything else is denied via a **per-run macOS
  Seatbelt profile** (`policy.py`), verified immediately before launch (`attest.py`), with
  scrubbed environment (`environment.py`), validated executables (`executables.py`), anchored
  writes (`fs_helper`, `safe_fs`) and process-tree cleanup (`procs.py`).
- Neo's own Python that runs inside a profile (the attestation probe and the write helper) starts
  with `-I -S` under an interpreter the profile already allows (`interpreter.py`): the running
  one, or else the base installation its virtual environment was made from. The helper's two
  modules are passed to it as source, not imported from the install folder. With data beside
  the checkout (the default) that folder is the data root, so it is private to every run,
  `.venv` included. If no allowed interpreter exists, every run is refused.
- **External agents** (`services/external_agents/`) run Claude Code / Codex-style CLIs as
  executors via `run`, called by the agent worker in place of the internal loop. Components cover
  detection, one-time validation (`validation`, `compat`), preflight, sign-in through the
  program itself (`login`; Neo reads no token), the choice of a plan (`auto`), disclosure assembly (`disclosure`: the only place their input is built; the user previews and
  approves any earlier message), snapshots of what changed, and usage windows.
- Claude Code and Codex run in **their own sandbox** (`own_sandbox.py`), which Neo configures for
  each run and which replaces Neo's profile, because sandboxes do not nest. Antigravity's own
  rules decide what it may do, a Seatbelt profile around it refuses the rest, and it gets no
  commands (macOS only). The others need Neo's profile, so they refuse to run on **Linux, Windows and Docker**. Neo-side tooling still works there with ordinary permissions and Git hardening, but is not OS-isolated: each command or
  test run needs the person's approval. Anchored writes (`safe_fs`) work on all three --
  Windows through handle-relative opens in `_safe_fs_windows.py` -- so undo, patch apply,
  delivery and checkpoints behave the same everywhere.
- **The computer's apps** (`services/computer/`): `host.py` is a small process of its own that
  reads a window as a list of named controls and presses or types by number, through the
  accessibility interface of each system (`drivers/mac.py`, `linux.py` for AT-SPI, `windows.py`
  for UI Automation). It decides nothing. `policy.py` puts each step in a risk class,
  the agent's permission resolver asks the person, `client.py` starts and ends the process, and
  `service.py` holds the sign on the screen, Stop and the pause while the person uses the app.
  A locked computer is left alone. `computer_show` rings one control (`mac_sign.py`,
  `windows_sign.py`; words in a notification on Linux) and waits until the person used it: it
  has no way to press. Where a Mac app names fewer than four of its controls, `mac_words.py`
  reads the words in a picture of that window with macOS's own text recognition. The picture
  stays in memory of that process; this is off until the person allows it, never done for a
  browser, and a press on such words is asked for every time unless they are plainly harmless.
  `lend.py` offers the same tools, under the same rules, to Claude Code and Codex for one run
  through `bridge.py` (MCP over stdio, a secret per run). Antigravity may start no program and
  reach nothing on this computer, so `door.py` listens on a port that serves these tools alone,
  and the barrier is opened for that port until the run ends.
  `choices.py` holds what the person decides, per profile: which AIs may (`service.blocked()` is
  asked before every call, so a yes that is taken back ends a task under way), rules for single
  apps and websites, asking before each step, a pause. When a choice cannot be read, the careful
  answer counts. `activity.py` lists what was done and empties it: the tool calls, both event
  tables, the messages and the approvals of a task that has ended.
- **Messages written ahead** (`services/waiting.py`, `api/routes/waiting.py`): one list per chat
  in the profile's database. A message leaves it only once its turn stands or a run has read it.
  The list goes on by itself, with no window open, after a turn that ended well; after a stop, a
  failure or a restart it waits for the person. "Send now" is read by Neo's own agent before its
  next step; a plain reply and the other engines are stopped and go on with it.
- **Deleting is final** (`db/session.py`): deleted text is overwritten in the file, and after a note,
  memory, chat or project is erased its words are folded out of the write-ahead log too (`empty_log`).
  Copies a person made themselves, such as backups, are theirs to delete.
- `services/disclosure/` labels data provenance and gates outbound disclosure.
  A private disclosure runs in a separate full copy and its changes need exact-diff review.

## Built-in engine

`services/native_runtime/` runs llama.cpp's `llama-server` as the `native` provider. It sits
behind `native_runtime_enabled` (off by default). While it is off nothing in it starts; Neo's
startup only reaps instance records a crashed Neo left, and reads that folder only if it
exists.

- **Pin and install** (`manifest.py`, `data/runtime_manifest.json`, `installer.py`, `host.py`).
  One upstream build, pinned per package by size and sha256. An install downloads into
  staging and checks the fingerprint. It extracts only `llama-server`, the libraries it loads
  and licence files, refusing absolute paths, `..` and links that leave the folder, and makes
  them private. It runs `--version` and `--list-devices` in a clean environment (sandboxed on
  macOS) and records a hash per file in `install.json`. Then it renames the folder into
  `runtime/llama.cpp/<build>-<package>/` and compare-and-swaps `current.json`, keeping the
  previous build for rollback. `host.preflight` says what a computer lacks;
  `scripts/setup_native_runtime.py` does the same from the command line or from a file.
- **Supervision** (`supervisor.py`, `launch.py`, `lifeline.py`). Each instance gets a free
  loopback port, a fresh key file, a clean environment and `--offline`. On POSIX a lifeline
  (`lifeline.py`, run with `python -I`) is the engine's parent and stops it when Neo's end of
  its stdin pipe closes, however Neo exits. On Windows a job object
  (`core/processes.ProcessTree`) ends the tree with Neo. Records under
  `<data>/runtime/instances/` let the next start reap what a crash left (`reap_orphans`).
- **Residency** (`residency.py`): one instance per model, foreground work first; background
  work uses what is loaded and never evicts.
- **Sandbox** (`sandbox.py`, `landlock.py`, `integrity.py`). `protection()` is what a launch
  is expected to get. Each instance records what it actually obtained, and the status route
  returns both, so the interface can say when a model runs with less.
  - macOS: a Seatbelt profile wraps the command. The engine reads no file in the home folder
    or Neo's data except its model, writes only its own temporary folder, and makes no
    outbound connection. `shader_cache.py` lets the verified binary compile its Metal
    programs once into Neo's own cache folder, so confined launches only read them.
  - Linux: the supervisor writes the rules (`confine.json`) and the lifeline applies them to
    the engine alone, between fork and exec. Landlock allows reading the model and the
    system's folders, running from the runtime folder and writing the temporary folder. From
    ABI 4 it allows binding only its own port and no connections; from ABI 6 it also scopes
    abstract sockets and signals. A seccomp filter refuses `socket(AF_UNIX)` and
    `io_uring_setup`, because Landlock cannot stop a connection to a Unix socket file. What
    applied is written to `sandbox.json`. A kernel that refuses gets an unconfined engine and
    a report that says why. `landlock.py` is standard-library only; the lifeline loads it by
    path.
  - Windows: the engine starts suspended. Its token is lowered to low integrity and read
    back (`integrity.lower`), its temporary folder is labelled low (`label_low`), and it is
    resumed inside the job object. If lowering fails, it starts at the normal level,
    reported as basic with the reason.
- **Client** (`client.py`): `NativeClient` is the OpenAI-compatible client, bound to an
  instance for one call, stoppable while the engine still reads the prompt.
- **Routes** (`api/routes/native_runtime.py`): status (readable with the engine off), setup,
  install (streamed progress), rollback, preferences, models, downloads, import, speed check,
  and the engine's licences (`THIRD_PARTY_NOTICES.md`).

The public CI check `.github/scripts/check_native_runtime.py` covers install verification, the
supervisor and client against a fake server, and the sandbox on each operating system, with
no model. The full suite, including real engines, is in the private test repository.

## Connectors and connected accounts

`services/integrations/` handles accounts (Google Calendar/Docs/Drive/Gmail) via **OAuth 2.0
Authorization Code with PKCE** (`oauth.py`), atomic token rotation, and sealed credential
storage (`vault.py`: AES-GCM, key from `NEO_CONNECTOR_MASTER_KEY[_FILE]`). `http.py` is the single
place a credential is attached to an outbound request. `capabilities.py` expresses what an
account may do in user-readable terms.

Connected accounts are the only connector type. The earlier user-added connector system
(OpenAPI, manual REST, MCP, stdio) has been removed; `agent_core/tools/connectors.py` now
only builds the per-chat catalog of built-in tools. External or workspace **writes always
require explicit approval**, and connecting an account requires a signed-in profile; guest
sessions cannot.

The OAuth redirect URI is a fixed setting (`integration_oauth_redirect_uri`), not derived from the
request, because providers match it exactly.

## Other subsystems

| Package / module | Purpose |
|---|---|
| `notes/` | Notes with folders, smart folders, locked (client-side encrypted) notes, versioned migrations, revisions and recovery. Server stores ciphertext; keys are wrapped by a password-derived key (`keys.py`). |
| `tasks/`, `calendar/` | Tasks and calendar events, proposals and a reminder sweep thread. |
| `projects/` | Chat projects and their files. |
| `gallery/` | Image library with thumbnails, vision descriptions and hybrid search. |
| `voice/` | Speech-to-text via faster-whisper (optional extra); model download and idle unload. |
| `local_models/` | Hardware-aware local-model recommendations and installs. |
| `llm_registry/`, `provider_runtime/` | Model registry/routing/health/usage; request audit, retries, rate limits, budgets. |
| `model_compare/` | Run one prompt across models. |
| `evaluation/` | Built-in evaluation suites and baselines. |
| `documents/` | Text of PDF, Office and scanned files, and what a chat gets of it (see [Chat](#chat)). |
| `new_version.py` | Asks GitHub for the latest release, once a day, only after a yes. Release tags must be plain (`v0.2.0`), and equal `app.__version__` and the versions in `pyproject.toml` and `frontend/package.json`. |
| `stay_awake.py` | Keeps the computer from sleeping while an answer or a run is under way. |
| `appearance.py`, `keybindings.py`, `sidebar_nav.py`, `chat_prefs.py` | Per-profile preferences (theme, keys, sidebar entries, chat defaults). |

## CLI and TUI

`pip install` adds a `neo` command (`app/cli/main.py`) that is a thin HTTP client over a running
server. Command groups: `status`, `health`, `agents`/`agent`, `web`, `providers`, `eval`,
`workspace`, `continuity`, `integration`, `research`, and `tui`. Global flags: `--api-url`
(`NEO_API_URL`), `--json` (`NEO_CLI_OUTPUT`), `--timeout`, `--no-color`. Exit codes: 1 input,
2 server unavailable, 3 API error, 4 denied. `neo tui` is a plain-terminal dashboard with
`--snapshot` for a single render.

## Operations

- **Health:** `/api/health/live` (process only; used by Docker), `/api/health`, and
  `/api/health/ready`: status only for anonymous callers (storage and SQLite, nothing that
  leaves the machine); the full `checks` object, cached 30 s, for a signed-in caller. `503`
  when not ready.
- **Logs:** standard uvicorn/Python logging to stdout.
- **Data to back up:** the data directory and the connector master key (see
  [setup.md](setup.md#backups-and-upgrades)).
- **Docker image:** multi-stage (frontend build, pinned SearXNG source, Python runtime). Runs as
  uid 10001 / gid 0 with `/app/data` group-writable so any uid works; entrypoint
  `python -m app.runtime`; healthcheck on `/api/health/live`.
- **Concurrency:** `max_concurrent_turns` bounds simultaneous chat turns;
  `max_concurrent_external_turns` bounds external CLI runs. Long work runs in daemon/worker
  threads with leases so a restart can recover or fail it cleanly.

## Conventions for contributors

- Add a feature as: `services/<feature>/` (logic + `store.py` + `initialize_<feature>_tables`),
  `api/routes/<feature>.py` (thin router), register the router and initializer in `main.py`.
- Never read settings through a module-level constant for anything profile-scoped; call
  `get_settings()` at use time so it resolves the active profile.
- Background threads must establish the profile context (`profile_database`) before touching
  storage.
- Do all path containment through `app/core/paths.py`, never string comparison or bare
  `Path ==`.
- Schema changes must be additive and idempotent; anything destructive needs a backup and a
  versioned ledger.
- Never log or persist secrets, raw tokens or full prompts; use the `redaction` helpers.
- Fixes must be **generic**: no special-casing particular topics, models or providers.
- Ruff must pass: `ruff check app`.
