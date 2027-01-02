# Neo

Neo is a personal AI that runs on your own computer. Chat with a model on your machine, ask
questions that need the web and see the sources, get a researched report, keep notes and tasks,
let Neo remember what you tell it, and have an agent work on your code with your approval.

Your chats, notes and memories are files on your computer. They stay there unless you use a
model, search provider, GitHub connection or Google account that is somewhere else; a web search
sends its search words to the search provider.

## Install

One command installs Neo for you alone; no administrator, Python or Node.js is needed.

**macOS or Linux**, in a terminal:

```bash
curl -LsSf https://github.com/chwla/neo/releases/latest/download/install.sh | sh
```

**Windows**, in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -c "irm https://github.com/chwla/neo/releases/latest/download/install.ps1 | iex"
```

Then:

1. Install [Ollama](https://ollama.com/download), which runs the models, and open it.
2. Start **Neo** from Spotlight, your applications menu or the Start menu. It opens in your
   browser. Its icon is in the menu bar on a Mac and beside the clock on Windows; quit Neo there,
   or under Settings, General. Closing the browser leaves Neo running.
3. Create a profile. If Ollama has no chat model yet, Neo suggests one that fits your computer.

Coding apps in your project folders also need Git. On a Mac, `xcode-select --install` in Terminal
gets it; on Windows, [git-scm.com](https://git-scm.com); on Linux, your package manager.

The first start also fetches Neo's built-in web search in the background (about 100 MB on disk);
other search providers answer until it is ready.

**Update:** run the same command again. Your data is kept.

**Remove:** delete Neo's folder, which deletes your data too, and the shortcut:

| | Neo's folder (your data is in `data`) | Shortcut |
|---|---|---|
| macOS | `~/Library/Application Support/Neo` | `~/Applications/Neo.app` and `~/.local/bin/neo` |
| Linux | `~/.local/share/neo` | `~/.local/share/applications/neo.desktop` and `~/.local/bin/neo` |
| Windows | `%LOCALAPPDATA%\Neo` | **Neo** in the Start menu |

macOS on Apple Silicon is the main target of this beta. What works where is under
[Supported platforms](#supported-platforms-and-browsers); Docker and running from source are
under [Other ways to run Neo](#other-ways-to-run-neo).

## What Neo includes

- **Chat** with a model on your computer, or with one online that you add yourself. An answer is
  finished even when you close the page, and you can change a message and ask again.
- **Answers from the web, and research**: Neo opens the pages it finds and names those an answer comes
  from. Research looks into a question from several sides and writes a report.
- **A memory you control**: Neo remembers what you tell it, whichever AI you use: by itself, only
  after your yes, or only when you ask. Change, sort, export or delete anything. AIs online and
  coding apps see none of it until you allow it.
- **Notes, tasks, projects and a calendar**, which you can also fill from a chat: "add buy milk to my
  tasks".
- **Weather, money, time and sums**: the forecast for the next two weeks, sunrise and sunset, currencies,
  the time in another city, measures, dates, averages and the instalments of a loan are looked up or
  worked out, never guessed by a model.
- **Work on code** in your own folders, with your approval. The file changes of a task can be undone.
- **Google** Mail, Calendar, Docs and Drive, if you connect them. Nothing is sent or changed without
  your yes.
- **Your computer** (macOS, a preview on Linux and Windows; off until you switch it on in
  Settings): ask in any chat for something in one of your apps, and Neo opens the app, reads
  what it shows, presses buttons and types. It asks before the first step in each app, and
  every single time before it sends, deletes, buys, installs or changes a setting. It never
  fills in passwords or payment details, stays out of banking and password apps, and stops
  when you press Stop, press Esc twice (not on Linux) or lock the screen. Only an AI on your
  computer may do it until you allow online AIs, Claude Code, Codex or Antigravity, each by
  itself. You can close single apps and websites to it, always allow others, be asked before
  every step, pause it, and see and delete what it did. Say "show me how" and Neo rings one
  button after the other for you to press, and presses nothing itself.
- **Ask from anywhere**: switch on a shortcut in Settings (⌥ Space on a Mac, Ctrl+Alt+Space on
  Windows), press it in any app, and a small Neo opens over it. What you have selected there comes
  along, so you can have it explained, shortened, corrected or translated. The text stays in
  that window until you send your message, and only the AI that answers gets it. On Linux give the
  command `neo ask` a shortcut in the system's keyboard settings.
- **Workflows**: say in plain words what should happen, look at the steps Neo makes of it, and
  run them when you like or on a schedule. Each run is a chat you can read and answer.
- **Documents and photos in a chat**: drop in a PDF, Word, PowerPoint, Excel, OpenDocument or
  rich text file, a table (CSV), code or any other text, a scan or a photo of a page, and ask about
  it. The text is read on your computer. A short document goes to the AI whole; of a long one, the
  passages that fit your question, or all of it part by part when you ask for a summary. Under each
  answer stands which pages Neo looked at. Keys, certificates and saved passwords are not read.
- **An answer as a file**: under an answer, press ⋯ to print it or save it as PDF, save it as a Word
  document, or save its table for Excel. The file is made on your computer.
- **Reminders and timers**: write "remind me to call Mum at 6pm", "timer for 10 minutes" or "wake me
  up at 7", look at what Neo made of it and accept it. Timers and alarms ring until you press Stop.
  "What reminders do I have?", "How long does my timer still run?" and "Stop the timer" work too.
  Nothing rings while Neo is not open in the browser or the computer sleeps.
- **A link in a message**: paste one and ask about it, and Neo opens the page or PDF and answers from
  it. It opens no link in pasted text or code, none you ask whether it is safe, nothing on your own
  network, and nothing at all while web search is switched off.
- **Answers for where you live**: where an answer depends on the country, such as an emergency number
  or a tax, Neo answers for yours and says so. It goes by your computer's time zone, never by your
  location; choose another country in Settings, or none.
- **Questions that go on**: after "What is the capital of Australia?" you can ask "and how many
  people live there?". Neo then searches for the whole question. What you said about yourself and
  what stands in an answer is never searched for: Neo asks "Do you mean the weather in Canberra?".
- **Who holds an office now**: "Who is the president of France?", "Who is the CEO of Nestle?" and "When
  is Diwali?" are read from the article itself, so a small model does not give an old name.
- **No adult pages by accident**: searches leave them out unless the question asks for them.
- **No made-up sources**: when a figure in an answer stands in none of the pages Neo read, the answer
  gets no source for it. If nothing reliable is found, Neo says so, and you can still write "answer
  from what you know".
- **Somebody in danger**: a message such as "my dad has chest pain" gets the emergency number
  first, from Neo itself. The next steps are fixed words too, taken from first-aid pages: for the
  common emergencies, a fire, a smell of gas, too many tablets or somebody breaking in. No model is
  asked. Somebody in despair gets a number to talk to. Neo knows the common signs in English and a
  few in six other languages; it is no doctor and can miss one.
- **Texts to work on**: "translate to French: ...", "correct this: ...", "make this more polite: ...".
  The text goes to the model alone, without your chat or memories, and nothing in it is carried out,
  searched for or remembered.
- **Ask Neo about Neo**: "how do I switch you to light mode?" or "is my data private?" is answered
  from what is so, not from what a model guesses.
- **Write ahead**: send the next messages while Neo is still busy. They go out one after the
  other; change, reorder or remove them, or press "Send now" to bring one into what is running.
- **Ask on the side**: a quick question about the chat while an answer is still being written, or
  any time from the "+" menu. It knows the conversation; nothing of it is kept.
- **Saved prompts**: keep what you ask often, with blanks in [brackets], and put it in with "/".
- **Bring in your old chats** from ChatGPT or Claude: choose the file they send you, under Settings,
  General. It is read on your computer, and "Search chats" finds what was said in them.
- **Read aloud**: a button under each answer, with a voice that is on your computer already.
- **Talk instead of typing**: dictate a message, or go hands-free: Neo sends what you say when you
  pause and reads the answer aloud, and you can speak over it at any time. Your voice stays on your
  computer. It needs one download, with a button in Settings.
- **Your own Claude Code, Codex, Antigravity and other coding plans**: pick one, or choose
  Automatic and Neo gives each task to the plan with the most room left, moves on when one runs
  out, and falls back to its own model. You sign in with each program itself; Neo never sees the
  sign-in. When the plan you picked runs out in the middle of a task, Neo can carry on by itself
  once it has room again.
- **What is running**: one list of the answers, tasks, research and workflows under way, with what
  needs your yes first. Open or stop each from there.
- **Several coding tasks at once**: when another task is already working in a folder, Neo offers to
  work in a copy of it. You look at what changed there and bring it into your folder with one
  click: all of it or nothing, and you can undo it. If you changed the same file meanwhile, nothing
  is overwritten; Neo can combine both versions, or you leave that file out.
- **See what changed**: the changes of a task are shown file by file. Click a line number to write
  down what should be different, and put your comments into the next message.
- **See the page Neo built** beside the chat, in desktop or phone width. The page runs locked in: it
  can read files of its own project, but not Neo, your chats or your sign-in, and it loads
  something from the internet only after you say so. What a page stores lasts while it is open.
- **Small comforts**: a notice and a sound when a long answer is ready or Neo needs you, a computer
  that stays awake while Neo works, a Copy button on code, and a line when a new version is out.
  Neo looks for one only after you said yes: once a day, on GitHub, sending nothing about you.
### In technical terms

- Persistent chat with resumable background generations, progressive output, editable and
  rerunnable user messages, model-provided thinking traces, and provider/model/token/timing
  metadata. Idempotent submissions, expiring worker leases, fenced writes, and a
  generation-linked assistant row prevent duplicate transcript entries across retries,
  refreshes, and process restarts.
- Typed personal memory for profile facts, education, preferences, goals, projects, events,
  current activities, general memories, provenance, supersession, archiving, and deletion.
  It is saved by itself, only after a yes, or only when asked; any memory can be reworded, moved
  to a category of your own, always kept in mind, kept on this computer, exported or deleted.
  Models that don't run on your computer and coding apps see none of it until you allow it.
  Source replacement is reversible during an edit. Deleting a chat keeps what Neo learned from
  it until you delete the memory; a deleted memory is not silently brought back by later
  extraction.
- Conservative routing that distinguishes conversation, personal declarations, explicit
  internal commands, live-data requests, web research, and connector calls.
- Structured current weather, forecasts for the next two weeks, sunrise and sunset through
  Open-Meteo, currency conversion through Frankfurter, and the time here or elsewhere, sums
  (also in lakh, with a currency, as an average or as a loan's monthly instalment), measures and
  dates worked out on the computer itself instead of by a model.
- Multi-provider web search with page retrieval, relevance ranking, evidence extraction,
  release-date safeguards, citation validation, fallback providers, and persisted provider
  attempt/evidence audits. Search-result snippets help discovery only; claims and citations
  require successfully fetched page content.
- Notes, tasks, projects, files, artifacts, repositories, code indexes, symbol awareness,
  LSP, patches, guarded commands, tests, Git checkpoints, research, agents, recovery,
  evaluation, continuity, and export/import bundles.
- Connected Google accounts (Calendar, Docs, Drive, Gmail) through OAuth 2.0 Authorization
  Code with PKCE and atomic token rotation, with tokens sealed per profile with AES-GCM and
  never returned by read APIs. External or workspace writes need explicit approval, and
  connecting an account requires a signed-in profile; guest sessions cannot.
- An optional built-in engine (llama.cpp's `llama-server`, off by default; validated on Apple
  Silicon, a preview elsewhere) that runs local models without Ollama. Neo downloads one
  pinned, fingerprint-checked build, suggests models that fit the computer, and runs each in
  the operating system's sandbox where it has one. See
  [docs/setup.md](docs/setup.md#built-in-engine-preview).

## Architecture

```text
Browser (React + Vite)              Neo CLI
             \                        /
              \                      /
                 FastAPI application
             account/profile middleware
                         |
       routing, memory, search, agent, and safety services
                         |
       profile SQLite DB + local files + managed repo copies
                         |
       optional LLM, search, live-data, GitHub, and Google services
```

Every non-guest account has a registry record plus its own storage directory and SQLite
database. Guest profiles are temporary and removed when their session or the application
ends.

A folder can be attached in either of two ways. **Live** is the default and is what Agent
Mode is built around: Neo indexes the folder in place and the agent reads and edits those
files directly, the way a coding CLI does, with no copy and no delivery step. Every file a
run touches is journalled first, so the whole run can be undone. **Managed** is the
opt-in alternative, and keeps the older guarantee that the user's own files are never
written: Neo copies the supported text files, the agent edits the copy, and the user
applies the result themselves.

A chat can also work in **its own copy** of a live folder, so that several tasks can run at once.
Private files, installed packages and links are left out of the copy, and the chat names what is
missing. Only you bring changes back: Neo compares every file first, writes all of them or none,
finishes or takes back an interrupted write at the next start, and keeps what it replaced so that
you can undo it. Work in a copy is never deleted without asking you. A copy holds at most
20,000 files and 500 MB. Commands and tests run in a copy on macOS only.

Before a file is changed Neo may ask: always in the mode that asks first, and in AUTO mode once
a chat holds earlier messages or something private was read. One yes can cover all file changes
of that task, or those in one folder of the project. It covers nothing else, and nothing that
could not be undone. If the task reads your memories, notes, calendar, pictures or screen after
that, Neo asks once more.

External coding CLIs have a separate boundary. Claude Code and Codex run as you installed
them, with your own sign-in and inside their own sandbox, which Neo sets for each run: the
project and nothing else of yours, no network for the commands they run, and no start if the
sandbox cannot. Antigravity (macOS only) reads and edits the project in a barrier of Neo's and
runs no commands. Neo reads no token and passes none on. Other CLIs run under Neo's per-run
Seatbelt policy, on macOS only. Each gets the current task, its scoped workspace, and any
earlier message or note the user explicitly previews and approves. A private disclosure runs
in a separate full copy and its changes require exact-diff review before delivery.

Neo's own commands and test runs are sandboxed only where a sandbox exists (macOS).
Everywhere else -- Windows, Linux, Docker, or a Mac whose sandbox check fails -- a
command or test suite would run with your whole user account, so Neo never runs one
unattended there: every launch needs your approval of that exact command, after Neo
has said what running it unsandboxed exposes. AUTO mode asks too. The rule is enforced
at the moment each process starts (`app/services/isolation/launch.py`), not only in
the interface. On Windows, Neo never starts a `.cmd` or `.bat` file (which `cmd.exe`
would re-parse): `npm` and `npx` run as `node` with their own script, and any other
batch shim is refused.

File edits are the same on every platform. A write goes to a temporary file beside the
target and is renamed over it, so a write that is refused -- the file open in another
program, read-only, the disk full -- leaves the original bytes in place. A file that is
not UTF-8 is edited in its own encoding, or the edit is refused; it is never rewritten
with replacement characters. Undo, patch apply, delivery and checkpoints use anchored
writes that cannot be redirected out of the folder by a symlink or junction, on macOS,
Linux and Windows alike.

### Reaching your folder

Neo runs on macOS, Linux and Windows from one code path. What differs is only how the
server process comes to see your files.

Run directly on the host and it already does: any absolute path works, and
`NEO_WORKSPACE_LIVE_ROOTS` can stay unset.

In a container it can only reach what is mounted. `docker-compose.yml` bind-mounts one
host directory at `/workspace` and sets `NEO_WORKSPACE_LIVE_ROOTS=/workspace`; folders are
then attached by their path **inside** the container (`/workspace/code/my-app`), not the
host path it came from. **Your home directory is the default**, so projects open where
they already live. Copy `.env.example` to `.env` only if you want to narrow it:

| Host | `NEO_WORKSPACE_HOST_ROOT` | Also needed |
|---|---|---|
| macOS | `/Users/you` | - |
| Linux | `/home/you` | `NEO_UID=$(id -u)`: see below |
| Windows (Docker Desktop) | `C:\Users\you` | - |
| WSL2 | `/home/you` | - |

Open a folder is a browser, not a text field: it lists what is under the root and you
navigate to the project you want. Everything on disk is listed, hidden folders included,
because `.dotfiles`, `.vscode` and a repository's `.git` are ordinary folders to a coding
agent.

The selected workspace scopes Neo's internal file tools. Their permission resolver in
`app/services/agent_core/permissions.py` governs reads, writes and commands; the
external CLI boundary also needs its operating-system policy and validation. The picker's rules
(`app/services/repos/safety.py`) decide which folders may be opened at all, for live and
managed attachment alike:

- `/workspace` itself is **browse-only**: a root holds projects, it is not one. When roots
  are configured, every attached folder must live under one of them.
- Folders that hold credentials or other apps' private data are refused, whether you pick
  the folder itself, something inside it, or a folder that contains it: `.ssh`, `.aws`,
  `.config/gcloud`, the coding CLIs' own homes (`.claude`, `.codex`, `.cursor`, `.gemini`),
  shell histories, the macOS keychains and browser profiles (which also rules out
  `~/Library` as a whole). The list is checked under your home directory and under each
  configured root, so it holds inside a container too.
- Neo's own data directory is refused, including any folder that contains it: it holds
  every profile's database and the connector key.
- On Windows, `%APPDATA%`, `%LOCALAPPDATA%` and `%PROGRAMDATA%` are refused whole (browser
  profiles, saved credentials and the DPAPI keys all live there), as is anything under
  `AppData`; on Linux, `~/.config`, `~/.gnupg`, `~/.docker`, `~/.kube` and the keyrings.
  These are decided from the path alone, before Neo looks inside the folder.
- Symlinks and Windows junctions are refused, `..` cannot escape the root, and the system
  trees (`/etc`, `/usr`, `/System`, …), the account containers (`/Users`, `/home`) and
  `$HOME` itself stay refused as they always were. Neo's own file tools (`glob`, `grep`,
  `list_dir`) never follow a link or junction out of the folder either.

Other broad folders such as `Desktop` and `Documents` are not refused by name. Attaching
one indexes everything in it, so pick the project folder inside instead.

**Linux uid.** A bind mount keeps the host's ownership, so a container running as another
user can read every file and write none of them. Set `NEO_UID` to your own `id -u`; the
image keeps `/app/data` group-owned by 0 and group-writable so that any uid still works.
macOS and Windows need nothing: Docker Desktop maps ownership for you. A write that fails
this way is reported with this cause named, not as a bare "Permission denied".

**Windows.** Attach folders by their container path. Keep projects on the Linux side of
WSL2 where you can: a `C:\` or `\\wsl$` mount crosses a filesystem bridge and is
markedly slower. Native Windows paths, drive letters, UNC shares and junctions are all
handled; separate multiple roots with `;` when configuring a native Windows Neo, and with
`:` inside the Linux container.

Line endings are preserved: editing one line of a CRLF file leaves the rest of the file
untouched, on every platform.

## Other ways to run Neo

### Local development

Requirements:

- Python 3.12 or newer
- Node.js 20 or newer (22 is what CI builds with)
- npm
- optionally Ollama or an OpenAI-compatible model endpoint

```bash
python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install --no-deps -e ".[dev]"
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

On Windows (PowerShell) the same steps are:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m pip install --no-deps -e ".[dev]"
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

`requirements.txt` holds the exact versions Neo is tested with; `pyproject.toml` carries only
lower bounds, and installing from it alone resolves to a different, untested set. Stop the
server with Ctrl+C: it exits within a few seconds even while a browser tab holds a stream open.

Web search needs no setup: the first start installs Neo's built-in SearXNG in the background
(about 100 MB, into your application-data folder, its packages kept apart from Neo's), and it is
the default search provider. Run `python scripts/setup_searxng.py` to install it ahead of time
instead.

In another terminal:

```bash
cd frontend
npm ci
npm run dev
```

Open `http://127.0.0.1:5173`. Vite proxies `/api` to
`http://127.0.0.1:8000` by default. Set `VITE_API_PROXY_TARGET` only when the
development backend is elsewhere.

### Docker

The multi-stage image compiles the frontend, installs the backend, removes any stale static
bundle, and copies only the newly built interface into the runtime image.

The connector master key is generated on first run inside the data volume, beside the data
it protects (see [Connector master key](#connector-master-key)); nothing has to be supplied.

```bash
docker build -t neo:local .
docker run --name neo \
  -p 127.0.0.1:8000:8000 \
  -v neo_data:/app/data \
  --add-host=host.docker.internal:host-gateway \
  neo:local
```

Open `http://127.0.0.1:8000`. The default container expects Ollama at
`http://host.docker.internal:11434`, uses `qwen3-coder:30b`, and searches with
the built-in SearXNG backed by DuckDuckGo and Bing HTML fallbacks. Override any
`NEO_*` setting with `-e`.

SearXNG runs inside Neo's own process rather than as a second container:
`searx.webapp` is a Flask WSGI app, so the image bakes in its source tree at a
pinned commit and `app/services/search/searxng_embedded.py` imports and calls it
directly. Nothing binds an extra port, and `docker-compose.yml` maps
`host.docker.internal` to the host the same way `--add-host` does above, so `docker run`
and `docker compose up` are equivalent. To use a SearXNG you run yourself, set
`NEO_SEARCH_PROVIDER=external_searxng` and `NEO_SEARXNG_URL` to its address.
On Docker Desktop, `host.docker.internal` is normally available without the explicit
`--add-host` option. With Docker Engine on Linux, Ollama also has to listen on Docker's address:
see [Reaching Ollama from the container](docs/setup.md#reaching-ollama-from-the-container).

Ollama on the host is optional once the built-in engine is on (`-e NEO_NATIVE_RUNTIME_ENABLED=true`,
or the same line in `.env` for Compose). It runs models inside the container on the processor,
and keeps the engine and its models in the data volume (`NEO_NATIVE_HOME=/app/data/native`).

Persistent state is under `/app/data`; do not run the container without a volume if the
profile must survive replacement. The image runs as the unprivileged `neo` user.

## Health and readiness

- `GET /api/health/live` is a process-only liveness probe.
- `GET /api/health` reports basic storage, search, and Ollama availability.
- `GET /api/health/ready` answers anonymous callers with only `{"status": ...}`, from a
  cheap check of writable storage and SQLite: these routes need no session, and any web page
  can make a browser request them, so nothing an anonymous caller triggers may start a web
  search or a model call or reveal a path. A signed-in caller gets the full report -- storage
  (with its path), the selected chat model, the configured search provider, voice and the
  connector key -- computed at most once every 30 seconds.

The Docker health check uses `/api/health/live`, so a temporarily unavailable model or search
provider does not create a container restart loop. Treat `/api/health/ready` as the
pre-traffic and pre-release gate. A readiness `503` means Neo is alive but a required
dependency is not ready; inspect the returned `checks` object instead of restarting blindly.

## Configuration and secrets

Backend settings use the `NEO_` prefix and may be placed in `.env` for local development.
Provider API keys are read from environment references. Connector credentials and OAuth
tokens are encrypted per profile with AES-GCM and are never returned by read APIs.

Model configurations may name an environment variable for their key (`api_key_env`). A key
from the server's environment is only ever sent over `https` to its own provider's host
(`OPENAI_API_KEY` to `api.openai.com`, and so on), never to an IP address, never after a
redirect, and never for a guest session. Neo's own search keys cannot be named at all.
`NEO_PROVIDER_KEY_HOSTS=MY_API_KEY=llm.example.com` allows a self-hosted endpoint. This
stops a profile from sending an operator's key to a server of its choosing; it does not
stop any non-guest profile from *spending* that key at its provider, and any process
running as the same OS user can read the server's environment directly.

### Connector master key

Connected Google accounts, bring-your-own OAuth client secrets and GitHub tokens are sealed
under one machine-level key. It is generated on first run at
`NEO_CONNECTOR_MASTER_KEY_FILE` (in the image, `/app/data/secrets/connector-master-key`;
otherwise `.neo-connector-master-key` beside the profiles), readable only by your account
(mode `0600`; on Windows an access list restricted to you). `NEO_CONNECTOR_MASTER_KEY`
supplies one inline instead. **Back it up with your data**: without it those records cannot
be read.

What Neo does in each case:

- **First run**: generates the key, but only if no profile holds sealed records.
- **Key file missing while sealed records exist**: Neo refuses to mint a new key and says so,
  naming the missing key's fingerprint. Restore the file from a backup and restart.
- **Unreadable or damaged**: an error naming the fix; the file is never replaced.
- **Replaced by an operator**: accepted; accounts sealed under the old key show
  "reconnect required" instead of failing.
- **Rotation** (re-sealing everything under a new key) is not supported in this release.

**Resetting the key is destructive.** If no backup exists, start once with
`NEO_CONNECTOR_KEY_RESET=<fingerprint>`, copied from the refusal message (the value `1`, or
any other value, does nothing). That generates a new key and permanently destroys every
sealed record on every profile: each connected account must be reconnected and each OAuth
client secret and GitHub token entered again. Passwords, chats, notes (locked notes included),
memories and files are not affected. The reset is recorded, and because the fingerprint it
names is then gone, leaving the variable set can never trigger a second one.

Do not expose port 8000 directly to an untrusted network. The `docker run` example above and
`docker-compose.yml` publish it on `127.0.0.1` only, and that is deliberate: anyone who can reach the port can start a guest
session or register a profile, and a session can open folders under the workspace root and
run allowlisted commands there (unsandboxed outside macOS, each only after explicit
approval). Profile cookies are HTTP-only and same-site; behind an HTTPS reverse proxy set
`NEO_COOKIE_SECURE=true` so they are also marked `Secure`. Internet-facing deployments must
add an authenticated TLS reverse proxy before exposure.

## Supported platforms and browsers

One code path runs on macOS, Linux and Windows. The table says exactly what differs; a
row that says "supported" has that capability working the same way on every platform.

| Capability | macOS | Linux | Windows | Docker |
|---|---|---|---|---|
| Install, start, serve, chat, memory, notes, search, agent file tools | supported | supported | supported | supported |
| Agent undo, patch apply, delivery, Git init and checkpoints (anchored writes) | supported | supported | supported | supported |
| AUTO mode edits files unattended (managed copy and live folder) | supported | supported | supported | supported |
| Commands and test runs sandboxed | Seatbelt | **no**: each run needs your approval | **no**: each run needs your approval | **no**: each run needs your approval |
| Claude Code and Codex, in their own sandbox | supported | preview | preview; Claude Code edits files but runs no commands | **no** (not in the image) |
| Antigravity, which edits files but runs no commands | supported | **refused** | **refused** | **no** (not in the image) |
| Other coding CLIs, in Neo's sandbox | supported | **refused** (no validated sandbox) | **refused** (no validated sandbox) | **refused** |
| Using the apps on your computer | supported (macOS asks you to allow "Neo Helper") | preview; under Wayland no keys in other apps | preview; not programs that run as administrator | **no** (a container cannot reach them) |
| Built-in engine (opt-in) | Apple Silicon: Metal or processor (validated, below); Intel: processor (preview) | preview: x86-64 processor or Vulkan; arm64 processor | preview: x86-64 processor or Vulkan | preview: processor only |
| Built-in engine protection | Seatbelt: full | Landlock: full on Linux 6.7+, partial on 5.13 to 6.6, basic without it | low integrity: partial (it can read your files) | Landlock where Docker allows it |
| Text in scans and photos | read by macOS itself | with `tesseract`, if installed | read by Windows itself (preview) | **no** |
| Browsers | Chrome, Edge 111+ / Firefox 121+ / Safari 16.2+ (iOS 16.2+): the floor in `browserslist` (`frontend/package.json`) |

A Linux or Windows sandbox for Neo's own commands and tests is not in this release; the
per-run approval, with the exposure spelled out on the card, is the rule until it is.

The built-in engine is off unless `NEO_NATIVE_RUNTIME_ENABLED` is on. It is validated on the
configuration it has been run on: a MacBook with an M5 and 32 GB on macOS 26.7, with the pinned
build (llama.cpp `b12977`, `macos-arm64`) running models on Metal and on the processor, under
Seatbelt at full protection. Other Apple Silicon Macs are expected to behave the same but have
not been run. Everything else is a preview:

- **Linux:** checked in containers without a model. On arm64 (Docker Desktop, Linux 6.12),
  Landlock and the socket filter were applied and every probe from inside the engine was
  denied. On x86-64 emulated on Apple Silicon, Landlock was unavailable and the protection
  was reported as Basic. No model has been run on Linux, and no physical x86-64 machine or
  Vulkan device has been checked.
- **Windows:** low integrity is covered by tests only. No model, Vulkan device or antivirus
  product has been checked on Windows hardware.
- **Intel Macs and Docker:** not run with a model.

Where each build has been run and checked is recorded per package in
`app/services/native_runtime/data/runtime_manifest.json` (`validated`). Settings → Advanced →
Built-in engine shows the protection an engine actually got, and why when it is less.

Every push runs `.github/workflows/ci.yml`: lint, the workspace-containment and data-safety
checks, the agent-loop and CLI checks, and a startup smoke on macOS, Linux and Windows
(Python 3.12, 3.13 and 3.14), the frontend production build on all three, and the Docker
image smoke test. The built-in engine is checked there without a model: install verification
against a fixture archive, the supervisor and client against a fake server, and its sandbox
enforced on each operating system. The scripts are in `.github/scripts/`.

## Validation

Run the project checks before publishing an image:

```bash
.venv/bin/ruff check app
cd frontend
npm run build
```

Then build the Docker image, wait for readiness, exercise chat/memory/search/connectors, and
restart the container to confirm persistence:

```bash
docker build -t neo:local .
curl -fsS http://127.0.0.1:8000/api/health/ready
docker restart neo
curl -fsS http://127.0.0.1:8000/api/health/ready
```

## Repository map

```text
app/                 FastAPI routes, services, persistence, models, CLI, and TUI
frontend/            React/Vite application and browser API client
.github/workflows/   CI: lint, safety checks and startup on macOS/Linux/Windows, frontend build, Docker smoke
.github/scripts/     The checks CI runs: agent tools, workspace safety, CLI and platform behaviour, smoke
docs/                Setup, backend and frontend guides
docker/searxng/      Settings for the SearXNG that runs inside Neo's process
Dockerfile           Production frontend/backend image
pyproject.toml       Python package and tooling configuration
```

## Documentation

- [Setup guide](docs/setup.md): install, configure and run Neo
- [Backend guide](docs/backend.md): architecture, storage, security, every subsystem
- [Frontend guide](docs/frontend.md): structure, state conventions, testing, benchmarks

## License

Neo is licensed under the [Apache License 2.0](LICENSE). Copyright 2026 Soham Chawla.

This license applies to the entire codebase, including every version and commit of Neo
published in this repository before this notice was added.

The search engine (SearXNG, AGPL-3.0) and the built-in engine (llama.cpp) that Neo downloads
are third-party software under their own licences: see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
