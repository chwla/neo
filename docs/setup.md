# Setting up Neo

This guide takes you from a fresh checkout to a running Neo. Pick one of two paths:

- **[Docker](#option-a-docker)**: the production shape. One container serves the API and the
  built interface on port 8000. Best for just using Neo.
- **[Local development](#option-b-local-development)**: a Python virtualenv plus the Vite dev
  server. Best for changing Neo's code.

Both need a language model. Neo does not ship one; see [Choose a model](#choose-a-model).

---

## Prerequisites

| Need | For | Notes |
|---|---|---|
| Docker + Docker Compose | Option A | Docker Desktop on macOS and Windows. |
| Python 3.12+ | Option B | `python3 --version` |
| Node.js 20 or newer + npm (CI uses 22) | Option B | `node --version` |
| A model endpoint | Both | [Ollama](https://ollama.com) (default) or any OpenAI-compatible endpoint. |

Platform support: macOS, Linux and Windows all run the same code, including agent undo,
patch apply, delivery and Git checkpoints. What differs is the sandbox: only a validated macOS
install has one, so elsewhere Neo's own commands and test runs each need your approval, and only
the coding CLIs that bring a sandbox (Claude Code, Codex) can run. The README's "Supported platforms"
table lists every difference.

---

## Choose a model

Neo talks to a model over HTTP. Three options:

**Ollama (default).** Install Ollama, start it, and pull a chat model:

```bash
ollama pull llama3.2:3b          # small default for local runs
# or, for the Docker defaults:
ollama pull qwen3-coder:30b
```

Optional extras Neo will use when present:

| Model | Used for | Setting |
|---|---|---|
| `nomic-embed-text:latest` | Semantic memory recall and gallery search | `NEO_MEMORY_EMBEDDING_MODEL`, `NEO_EMBEDDING_MODEL` |
| `qwen2.5vl:7b` | Describing gallery images | `NEO_VISION_MODEL` |

Without an embedding model, recall falls back to keyword search; chat still works.

**Neo's built-in engine.** Runs models without Ollama; off unless
`NEO_NATIVE_RUNTIME_ENABLED=true`. Validated on Apple Silicon, a preview elsewhere. See
[Built-in engine](#built-in-engine-preview).

**OpenAI-compatible endpoint.** Set `NEO_OPENAI_COMPAT_BASE_URL`, `NEO_OPENAI_COMPAT_MODEL`,
and put the key in the environment variable named by `NEO_OPENAI_COMPAT_API_KEY_REF`
(default `OPENAI_API_KEY`). Providers and models can also be added in the app under
the model registry settings; those are stored per profile in `neo_llms.json`.

---

## Option A: Docker

```bash
git clone <your-repo-url> neo
cd neo
docker compose up -d --build
```

Open <http://127.0.0.1:8000>. On first launch you create a profile (see
[First run](#first-run)).

What this does:

- Builds the React interface, installs the backend, bakes in a pinned SearXNG, and serves
  everything from one origin on port 8000.
- Mounts the named volume `neo-data` at `/app/data`. **All profiles, chats, memories and keys live
  there**; do not run without a volume if you want data to survive replacing the container.
- Mounts your home directory at `/workspace` so Agent Mode can open projects where they
  already live.
- Publishes port 8000 on `127.0.0.1` only. See [Security notes](#security-notes) for why.

> **Note:** Compose creates the `neo-data` volume on first `up`. To keep using a volume that
> already holds your profiles, name it in a `docker-compose.override.yml` next to
> `docker-compose.yml` (Compose merges it in automatically, and git ignores it):
>
> ```yaml
> volumes:
>   neo-data:
>     external: true
>     name: <the existing volume's name>
> ```

### Configure with `.env`

Copy the template next to `docker-compose.yml`; Compose reads it automatically.

```bash
cp .env.example .env
```

| Variable | When you need it |
|---|---|
| `NEO_WORKSPACE_HOST_ROOT` | To narrow what Agent Mode can reach. Defaults to your home directory. macOS `/Users/you`, Linux/WSL2 `/home/you`, Windows `C:\Users\you`. |
| `NEO_UID` | **Linux only.** Set to `$(id -u)` so the container can write your files. Not needed on macOS/Windows. |
| `NEO_GOOGLE_OAUTH_CLIENT_ID` / `_SECRET` | To connect a Google account. See [Google](#connecting-a-google-account). |
| `NEO_WITH_VOICE=1` | Set in the shell when building, to include speech-to-text (adds a few hundred MB). |

Folders are attached by their path **inside** the container: a project at `~/code/my-app` is
`/workspace/code/my-app`. The folder picker in the app browses for you.

### Reaching Ollama from the container

The image expects Ollama at `http://host.docker.internal:11434`. Docker Desktop provides that
name. On Linux, add `--add-host=host.docker.internal:host-gateway` (with `docker run`) or an
`extra_hosts` entry (with Compose), or set `OLLAMA_BASE_URL` to an address the container can
reach.

With Docker Engine on Linux, Ollama has to listen where a container can reach it too: on its own
it only answers programs outside of containers. Find Docker's address with
`ip -4 addr show docker0` (usually `172.17.0.1`), run `sudo systemctl edit ollama.service`, and
add:

```ini
[Service]
Environment="OLLAMA_HOST=172.17.0.1:11434"
```

Then run `sudo systemctl restart ollama`. In a terminal the `ollama` command needs the same
`OLLAMA_HOST`. Do not use `0.0.0.0`: that opens Ollama to your whole network. If Neo still finds
no models, a firewall on the computer may be in the way.

### Plain `docker run`

```bash
docker build -t neo:local .
docker run --name neo -p 127.0.0.1:8000:8000 -v neo_data:/app/data \
  --add-host=host.docker.internal:host-gateway neo:local
```

### Production secrets

Connected accounts, OAuth client secrets and GitHub tokens are sealed under one master key.
In the image it lives at `/app/data/secrets/connector-master-key` (`NEO_CONNECTOR_MASTER_KEY_FILE`),
inside the data volume, and Neo generates it there on first run, mode `0600`. Nothing has to be
created by hand. `NEO_CONNECTOR_MASTER_KEY` supplies a key inline instead.

**Back this key up with your data.** If it goes missing while sealed records exist, Neo will
not quietly make a new one: it refuses, naming the missing key's fingerprint. Restore the file
and restart. Only if no backup exists, start once with `NEO_CONNECTOR_KEY_RESET=<that
fingerprint>`; that is a destructive reset -- every connected account on every profile must be
reconnected, and every OAuth client secret and GitHub token re-entered. Passwords, chats, notes,
memories and files are untouched. See "Connector master key" in the README for every case.

If the container later runs as a different user (`NEO_UID`), the key becomes unreadable and Neo
says so rather than replacing it; run as the original user again.

---

## Option B: Local development

### 1. Backend

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt   # the tested versions
.venv/bin/python -m pip install --no-deps -e ".[dev]"
# optional speech-to-text:
.venv/bin/python -m pip install -e ".[voice]"
```

Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m pip install --no-deps -e ".[dev]"
```

Create a `.env` in the repo root (copy `.env.example`; on Windows `copy .env.example .env`) or
export variables to change any default:

```bash
NEO_DEFAULT_MODEL=llama3.2:3b
```

Web search works with nothing to configure. Neo's built-in SearXNG is the default provider, and
Neo installs it by itself the first time it starts (about 100 MB, into your application-data
folder: `~/Library/Application Support/Neo/searxng` on macOS, `%LOCALAPPDATA%\Neo\searxng` on
Windows, `~/.local/share/neo/searxng` on Linux; its packages are kept apart from Neo's own).
Searches use DuckDuckGo, Bing and Wikipedia until it is ready. To do
that ahead of time, or on a machine that should not download on its own
(`NEO_SEARXNG_AUTO_INSTALL=false`), run `python scripts/setup_searxng.py` once. Each profile can
pick another provider, or turn search off, in Settings > Web search.

On a native Windows install set `NEO_WORKSPACE_LIVE_ROOTS` to the folders Agent Mode may
attach, separated by `;` (for example `C:\Users\you\code;D:\projects`); unset, any folder
outside the refused trees is allowed.

Start the API:

```bash
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# Windows: .venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

There is **no auto-reload**; restart after changing backend code. Confirm it is up:

```bash
curl http://127.0.0.1:8000/api/health/live
```

By default, data is created next to the checkout (`neo_memory.db`, `profiles/`, `data/`, all
git-ignored). Set `NEO_DATA_DIR=/some/path` to keep everything in one folder instead.

Neo runs as **one process per data directory**. Do not start it with `--workers` or run a
second instance on the same data: a second server refuses to start ("Another Neo server is
already using ..."). Some state lives only in the running process (guest sessions, the chat
queue, what Stop cancels), and startup cleans up after a server that is no longer running.
Separate data directories can run side by side.

### 2. Frontend

In a second terminal:

```bash
cd frontend
npm ci
npm run dev
```

Open <http://127.0.0.1:5173>. Vite proxies `/api` to `http://127.0.0.1:8000`; if your backend is
elsewhere, set `VITE_API_PROXY_TARGET`. The backend refuses writes whose `Origin` is not its own,
so the proxy rewrites `Origin` for requests coming from the dev server's own page
(`frontend/devProxy.js`); requests from any other page keep theirs and are still refused.
Starting the backend with `NEO_DEV_CORS_ENABLED=true` is the alternative when you call the
backend from the dev origin directly, without the proxy.

### 3. Serving the built UI from the backend (optional)

```bash
cd frontend && npm run build
```

The backend serves `frontend/dist` itself on port 8000 when it exists (the Docker image uses
`app/static`); set `NEO_FRONTEND_DIR` to serve a build from somewhere else.

### 4. Checks

```bash
.venv/bin/ruff check app
cd frontend && npm run build
```

The checks CI runs are in `.github/scripts/` and work locally against this checkout:

```bash
.venv/bin/python -m unittest discover -s .github/scripts -p "check_*.py" -v
.venv/bin/python .github/scripts/smoke_neo.py
```

The larger test suites (frontend unit, browser end-to-end) and benchmarks are maintained in a
separate, private repository and run against an exact Neo commit.

---

## First run

1. Open Neo in a browser. You land on the **profile picker**.
2. **Create a profile** (username + password) or **Continue as guest**. A guest profile is
   temporary and deleted when its session or the app ends.
3. Each profile has its own database, files and memory. Nothing is shared between profiles.
4. Open the chat and send a message. If you see a model error, check
   [Troubleshooting](#troubleshooting).

---

## Optional features

### Web search

Set `NEO_SEARCH_PROVIDER` to one of:

| Value | Needs |
|---|---|
| `searxng` | **Default.** Built into the Docker image; a local install fetches it on first start, or with `python scripts/setup_searxng.py`, into `NEO_SEARXNG_SOURCE_DIR` (default: `searxng` in Neo's application-data folder). Runs on Windows, macOS and Linux. |
| `external_searxng` | `NEO_SEARXNG_URL` pointing at your own instance. |
| `duckduckgo`, `bing_html` | Nothing (keyless; can be rate-limited or blocked on some networks). |
| `tavily`, `brave`, `serper` | An API key: `NEO_TAVILY_API_KEY`, `NEO_BRAVE_API_KEY`, `NEO_SERPER_API_KEY`. |
| `disabled` | Nothing; turns web search off. Research Mode then refuses to start. |

`NEO_WEB_SEARCH_FALLBACK_PROVIDERS` is a comma-separated list tried after the primary fails;
it defaults to `duckduckgo,bing_html`. A keyed provider is the most reliable choice on networks
that block the keyless ones.

### Research Mode on a CPU-only machine

Research does the same work on every machine: the same questions, sources and checks. A
slower machine takes longer; it never gets a shallower run. Expect, with a 3B model on a
laptop CPU (about 5-10 tokens a second), roughly 10-20 minutes for Quick and 30-60 for
Standard. With a GPU or a hosted API, a few minutes.

- Each mode's time limit grows to fit the measured speed of your model on your machine.
  Before a model has answered here, Neo estimates its speed from the hardware.
- At the limit, a run stops searching, writes up what it has verified, and says where it
  stopped. Findings are never invented to fill a report.
- Only one research run uses a local model server at a time; a second one waits ("Waiting
  for another research run") rather than slowing both down.
- Findings carry a strength: verified, limited support, single source, sources disagree, or
  one side only. Verified findings are unlabelled; in the app the others mark their citation
  pill (hover it for why), and "sources disagree" / "one side only" stay visible in the text.
  Confidence, how the run went and passages that were read but could not be verified are
  under "About this research" at the end of the report, never stated as findings.
- If Ollama is not running, research says so within seconds; if web search is unavailable it
  stops before planning. A slow first answer while the model loads is not treated as a failure.
- To check research on your own machine, run
  `python scripts/research_live_check.py --profile <profile-id> --depth quick "<question>"`.
  It runs through the normal job pipeline (the run appears in Research history) and prints
  status, timings, findings and whether every citation resolves.

### Built-in engine (preview)

Neo can run local models itself, without Ollama, through llama.cpp's `llama-server`. It is
off unless you turn it on, in `.env` or the environment Neo starts with:

```bash
NEO_NATIVE_RUNTIME_ENABLED=true
```

Then restart Neo. With it on:

- Neo offers models that fit the computer. Choosing one downloads the engine (12 to 39 MB:
  one pinned llama.cpp build, whose fingerprint Neo checks before using it), the model, and
  a small model for memory search. A model with its own licence terms shows them first.
- **Neo built-in** appears in the model picker beside your other providers.
- Ollama keeps working as before. Your Ollama models, chats and settings are not changed or
  moved. Turning the engine off again (remove the line, restart) leaves Neo as it was; the
  engine and any models it downloaded stay on disk until you delete them.
- **Settings → Advanced → Built-in engine** shows its version, where it runs models (graphics
  or processor), how long an unused model stays loaded, an optional speed check, its
  protection, and the licences of the engine's components.

| Computer | Runs models on | Needs |
|---|---|---|
| Mac with Apple Silicon | graphics (Metal) or processor | macOS 13.3 or later |
| Mac with Intel | processor | macOS 13.3 or later |
| Linux x86-64 | graphics (Vulkan) or processor | glibc 2.34+, OpenSSL 3, `libgomp1`; for graphics, `libvulkan1` and a Vulkan driver |
| Linux arm64 | processor | glibc 2.34+, OpenSSL 3, `libgomp1` |
| Windows x86-64 | graphics (Vulkan) or processor | |

NVIDIA CUDA and AMD ROCm builds and Windows on Arm are not offered yet. When a computer
cannot run the engine, Neo says why instead of offering it.

One copy of the engine and of each model serves every profile on the computer. They live in
`~/Library/Application Support/Neo` (macOS), `%LOCALAPPDATA%\Neo` (Windows) or
`${XDG_DATA_HOME:-~/.local/share}/neo` (Linux); set `NEO_NATIVE_HOME` to use another folder.

Without internet, install the engine from the exact release archive Neo pins, copied over
from another computer: **Settings → Advanced → Built-in engine → Install from a file**, or
`python scripts/setup_native_runtime.py --from-file ARCHIVE`. Models can be imported from a
GGUF file. The engine itself never uses the network: Neo always starts it offline.

#### How the engine is protected

A model file is data the engine parses, and parsers have had bugs, so Neo treats the engine
as untrusted. Everywhere, it listens only on this computer's loopback address with a fresh
key each launch, starts offline in a clean environment, runs only the verified binary, and
stops when Neo stops. Where the operating system has a sandbox, Neo also confines it:

| System | Sandbox | Level | The engine cannot | Not covered |
|---|---|---|---|---|
| macOS | Seatbelt | Full | read your files or Neo's data (only the model it runs); write outside its own temporary folder; make network connections | |
| Linux 6.7 or later | Landlock, plus a filter that blocks Unix sockets | Full | the same three | signalling your other programs, before Linux 6.12 |
| Linux 5.13 to 6.6 | the same | Partial | read your files or Neo's data; write outside its own temporary folder | network connections |
| Windows | low integrity | Partial | change your files or Neo's data (only its own temporary folder); interfere with Neo or your other programs | reading your files; network connections (Windows does not enforce them) |
| Anything else | none | Basic | | all of the above |

The Protection line under **Built-in engine** says which applies and what is not covered.
When a sandbox is missing or cannot be applied (a kernel with Landlock turned off, a container
that blocks it, an x86-64 container emulated on Apple Silicon), the engine still runs and the
line says **Basic**, with the reason. A loaded model that got less than expected is named
there too. `NEO_NATIVE_SANDBOX=false` turns the sandbox off and is shown the same way.

The table describes what each sandbox is built to enforce. What has actually been run:

- **Validated:** a MacBook with an M5 and 32 GB, macOS 26.7, with the `macos-arm64` build of
  llama.cpp `b12977` on Metal and on the processor, under Seatbelt (Full). Other Apple Silicon
  Macs are expected to behave the same but have not been run.
- **Preview, Linux:** containers only, without a model. On arm64 (Linux 6.12) Landlock and
  the socket filter held against every probe. On x86-64 emulated on Apple Silicon, Landlock
  was unavailable and the line said Basic.
- **Preview, Windows, Intel Macs and Docker:** no model run yet. Windows low integrity is
  covered by tests only.

Each engine build's checks are listed per package (`validated`) in
`app/services/native_runtime/data/runtime_manifest.json`.

In Docker, the image carries what the Linux engine needs and keeps the engine and its models
in the data volume. It runs models on the processor; Landlock applies when Docker's seccomp
profile allows it (Docker Desktop's does).

### Low-end and CPU-only machines

Neo does the same things on every machine. On a modest one it changes how it spends the
machine, not what it does. **Settings → General → Performance** offers three choices:

- **Auto** (the default) decides for you. The model counts as Light when it runs on the
  processor (in Ollama or the built-in engine), or when Neo has measured it reading prompts at
  under about 150 tokens a second or writing at under 10. Drawing counts as Light when your system asks for reduced motion or
  transparency, when the moving background cannot keep up, or on a device with four or fewer
  processor threads. Auto switches the model's tier at most once a day. The status lines
  under the setting say what Auto decided and why.
- **Light** and **Full** fix both. Your choice always wins over what Auto would pick.

On Light:

- Background model work (memory extraction, preparing the next turn) waits while a reply is
  being written, and it gives way within one prompt batch when you send a message.
- Neo sends a smaller prompt batch, so stopping background work takes seconds rather than
  most of a minute.
- Research starts in Quick. Standard and Deep keep their full depth when you pick them.
- A web answer whose citations could not be checked keeps the answer and lists its sources,
  rather than spending a whole extra generation rewriting it.
- The background shows one still frame, the glass panels become plain ones, and panel code
  is fetched when you open a panel rather than in idle time.

While a reply is being written, the background settles within about two seconds and moves again
when the reply is done. A model on this computer often runs on the same graphics chip that draws the
page, and writes faster when nothing moves. Choose Full to keep the background moving.

Aurora, Black hole, Galaxy, Moonlit sea and Silk are drawn by the graphics chip. On Full they drop to
half their frame rate while a reply is being written. A browser that draws graphics on the processor shows one still frame of them, and a browser
without WebGL shows Gradient in their place.

Whatever the tier, on any local model running on the CPU:

- The conversation prompt is laid out so that the engine can reuse what it has already read.
  A long conversation only reads the newest exchange each turn.
- After each reply Neo reads the next turn's fixed text while you type. A short greeting
  sends only the short core of the instructions.
- The context size is chosen from the memory your machine has free, and changed rarely,
  since every change reloads the model. Agent steps size their replies to fit it.

Three things help a low-end machine most:

- Serve the built interface (`cd frontend && npm run build`, then open port 8000) instead of
  the development server, which recompiles in the browser and costs CPU the model needs.
- Close other memory-hungry apps. Neo sizes its requests to the memory it finds free, but
  the engine keeps its own prompt cache in memory as well.
- On the built-in engine, run the optional speed check under **Built-in engine**. With
  graphics built into the processor, Neo runs models on the processor unless the check found
  the graphics faster.

### Connecting a Google account

Neo is installed, not hosted, so the OAuth client is yours:

1. In [Google Cloud Console](https://console.cloud.google.com), create a project and enable the
   APIs you want: Gmail, Google Calendar, Google Docs, Google Drive.
2. Set up its consent screen: choose **External** and add your own address as a test user.
3. Create a client of type **Desktop app**. It only asks for a name.
4. In Neo, open **Settings > Connected accounts** and paste the client ID and the client secret.

While the project is in testing, Google ends each connection after seven days, and you connect
again. To keep it, publish the app in your project. Google then warns you once that it has not
checked this app; it is your own.

Instead of step 4, `.env` can hold `NEO_GOOGLE_OAUTH_CLIENT_ID` and `NEO_GOOGLE_OAUTH_CLIENT_SECRET`.
If Docker publishes Neo on another port than 8000, set `NEO_INTEGRATION_OAUTH_REDIRECT_URI` to
`http://127.0.0.1:PORT/api/integrations/oauth/callback` as well.

### Voice input

In **Settings > Voice input**, press **Install** (60 to 130 MB) and then **Download** beside a speech
model. Both run on this computer only. The engine goes into Neo's application-data folder
(`voice/`), in exactly the versions Neo was tested with; delete that folder to remove it. There is
no engine for Macs with an Intel processor or for Windows on ARM.

In Docker, build with `NEO_WITH_VOICE=1` instead. Developers can install the `voice` extra by hand.
Without either, the microphone says what is missing and nothing else changes.

**Hands-free**, beside the microphone while it listens: Neo sends what you say when you pause, reads
the answer aloud while it is still writing it, and keeps listening. Speak over it to interrupt it, or
say "stop". The microphone is open until you press **End** or Escape; what it hears is written down
on this computer and not kept. With loud speakers Neo may take a moment to tell your voice from its
own; headphones help. A yes to something Neo asks is never taken by voice.

### External coding CLIs

Claude Code, Codex, Antigravity and similar CLIs can do Agent Mode tasks on your own plan. Install
the program, switch on **Allow external engines** in **Settings > Coding engines**, and connect it
there: Neo opens the program's own sign-in and checks that it works. Set `NEO_CLAUDE_CODE_BIN` /
`NEO_CODEX_BIN` if Neo does not find it. Claude Code and Codex use their own sandbox; this has
been run on macOS, and is a preview on Linux and Windows. Antigravity works on macOS: it reads
and edits the project and runs no commands, so it cannot run your tests. Every other CLI needs
a validated macOS install.

### Using the apps on your computer

Switch on **Settings > Your computer > Let Neo use this computer**. On a Mac, press **Ask my Mac**,
and switch on **Neo Helper** in the list macOS opens (Privacy & Security >
Accessibility). Then ask in any chat, for example "make a note with my shopping list".

If the switch is on and Neo still says it is not allowed, remove Neo Helper from that list with
the minus button and press **Ask my Mac** again: macOS was holding on to an older copy.

Linux and Windows are a preview. On Linux, press **Switch it on** if the page offers it: Neo reads
apps through the accessibility service of the desktop (AT-SPI). An app that was already open may
have to be opened again, and under Wayland Neo cannot press keys in other apps. Windows asks for
nothing more, but it keeps Neo away from programs that run as administrator.

### Command line

Installing the package adds a `neo` command that talks to a running server. Everything beyond
the health check needs a profile session, the same one the browser holds, so sign in once:

```bash
.venv/bin/neo status                 # works without signing in
.venv/bin/neo login --profile you    # prompts for the profile's password
.venv/bin/neo memory list
.venv/bin/neo tui
.venv/bin/neo logout
```

The session is kept in `%APPDATA%\neo\cli-session.json` on Windows and
`~/.config/neo/cli-session.json` elsewhere, readable by you only; `NEO_CLI_SESSION_FILE` moves
it. A command that needs a session you do not have exits with code 4 and says so. Use
`--api-url` or `NEO_API_URL` to point the CLI elsewhere (default `http://127.0.0.1:8000`).

---

## Health and readiness

| Endpoint | Meaning |
|---|---|
| `GET /api/health/live` | Process is up. Used by the Docker healthcheck. |
| `GET /api/health` | Basic storage, search and Ollama availability. |
| `GET /api/health/ready` | Without a session: only `{"status": "ready"\|"not_ready"}`, from writable storage and SQLite. Signed in: the full `checks` object (storage path, chat model, search provider, voice, connector key), cached for 30 seconds. A `503` means alive but not ready. |

---

## Backups and upgrades

- **What to back up:** the data directory (Docker: the `neo-data` volume at `/app/data`; local:
  `NEO_DATA_DIR`, or `profiles/` + `neo_memory.db` + `data/`) **and the connector master key**.
- **Upgrading:** rebuild and restart (`docker compose up -d --build`, or `git pull` + restart the
  backend + `npm ci`). Schema changes for new features are applied automatically at startup per
  profile.
- **Going back to an older version:** not supported on the same data; restore the backup made
  before upgrading. An older Neo does not know choices added since, such as "only on this
  computer" for a memory, and would treat it like any other.

## Security notes

- Port 8000 has no TLS. Do not expose it to an untrusted network. If you must, put an
  authenticated TLS reverse proxy in front, add its hostname to `NEO_TRUSTED_HOSTS`, and review
  the cookie settings.
- The Docker examples publish the port on `127.0.0.1` only. Anyone who can reach it can start
  a guest session or register a profile, and a session can open folders under the workspace
  root and run allowlisted commands there. Outside macOS those commands are not sandboxed.
  The `Host` check below stops browser-based attacks; it does not stop a client that connects
  directly, so do not widen the port binding.
- Requests with an unrecognised `Host` header are refused (DNS-rebinding defence); loopback
  names are always accepted.

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| "Backend API is not reachable" in the UI | The backend is not running on :8000, or `VITE_API_PROXY_TARGET` is wrong. |
| Chat returns a model error | Ollama is not running, or the model is not pulled. `ollama list`; check `NEO_DEFAULT_MODEL` and `OLLAMA_BASE_URL`. |
| Signed-in `/api/health/ready` shows `connector_key` not ok | The key is missing, unreadable or damaged; `detail` says which and what to do. See [Production secrets](#production-secrets). |
| Docker: `external volume not found` | A `docker-compose.override.yml` names a volume that does not exist here. Fix the name or delete the override; see the note under [Option A](#option-a-docker). |
| Linux: "Permission denied" writing to a project | Set `NEO_UID=$(id -u)` in `.env` and recreate the container. |
| Web search returns nothing | Provider disabled, blocked, or rate-limited. Try a keyed provider or fallbacks; see `/api/health`. |
| `untrusted_host` (400) | Request used a hostname not in loopback or `NEO_TRUSTED_HOSTS`. |
| Changes to Python code do nothing | No auto-reload; restart uvicorn. Also check you are not hitting a Docker Neo on the same port 8000. |
| `Another Neo server is already using ...` at startup | A Neo server is already running on that data directory (or uvicorn was started with `--workers`). Stop it, or set a different `NEO_DATA_DIR`. |

Next: [Backend guide](backend.md) and [Frontend guide](frontend.md).
