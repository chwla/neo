from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

active_profile_database_url: ContextVar[str | None] = ContextVar(
    "active_profile_database_url", default=None
)
active_profile_storage_dir: ContextVar[str | None] = ContextVar(
    "active_profile_storage_dir", default=None
)

#: Path settings whose defaults are relative; see ``Settings._anchor_relative_defaults``.
_RELATIVE_PATH_DEFAULTS = (
    "llm_config_path",
    "workspace_files_dir",
    "workspace_repos_dir",
    "skills_dir",
    "gallery_thumbnails_dir",
    "frontend_dir",
    "searxng_source_dir",
    "searxng_settings_path",
)


class Settings(BaseSettings):
    """Runtime settings for the local Neo memory service."""

    model_config = SettingsConfigDict(env_prefix="NEO_", env_file=".env", extra="ignore")

    host: str = Field(default="127.0.0.1")
    port: int = Field(default=8000, ge=1, le=65535)
    #: Vite and preview origins are accepted only when explicitly developing.
    dev_cors_enabled: bool = Field(default=False)
    data_dir: str | None = Field(default=None)
    database_url: str = Field(default="sqlite:///./neo_memory.db")
    qdrant_url: str = Field(default="http://localhost:6333")
    ollama_url: str = Field(
        default="http://127.0.0.1:11434",
        validation_alias=AliasChoices("OLLAMA_BASE_URL", "NEO_OLLAMA_BASE_URL", "NEO_OLLAMA_URL"),
    )
    chat_model: str = Field(default="llama3.2:3b")
    llm_provider: str = Field(default="ollama")
    default_model: str = Field(
        default="llama3.2:3b",
        validation_alias=AliasChoices("NEO_DEFAULT_MODEL", "NEO_CHAT_MODEL"),
    )
    openai_compat_base_url: str = Field(default="")
    openai_compat_api_key_ref: str = Field(default="OPENAI_API_KEY")
    openai_compat_model: str = Field(default="")
    chat_timeout_seconds: int = Field(default=240)
    #: How many chats may generate at once before further turns wait their turn.
    #: Neo is local-first and usually points at one model server, so letting every
    #: background chat start at once makes all of them slow rather than any of
    #: them fast. A profile that has set the preference overrides this; this only
    #: decides what a fresh profile does.
    max_concurrent_turns: int = Field(default=3, ge=1, le=10)

    # --- External agent executors (Claude Code, Codex) -----------------------
    #: Off by default, and deliberately so. An external executor is a
    #: credentialed, network-enabled process that runs its own agent loop and
    #: edits files -- strictly more privileged than anything Neo's command
    #: sandbox permits. Nobody should acquire that by upgrading.
    #:
    #: This is the *default* rather than the last word: a profile that opts in
    #: from the engine picker has its choice recorded in ``chat_preferences``,
    #: which is what ``chat_prefs.external_agents_enabled()`` reads. Opting in is
    #: still a deliberate act, it is simply one a person can perform from the
    #: interface that told them the engine was unavailable, instead of having to
    #: discover an environment variable.
    external_agents_enabled: bool = Field(default=False)
    #: Explicit paths to the CLIs. Empty means "look on PATH", which is what a
    #: normal npm -g install gives. Set these when Neo runs somewhere the login
    #: shell's PATH is not inherited.
    claude_code_bin: str = Field(default="")
    codex_bin: str = Field(default="")
    #: The other two install to ~/.local/bin, which plenty of login shells do not
    #: search -- so their specs name that directory as a fallback and these stay
    #: empty for almost everyone. Set one only to run a build from elsewhere.
    cursor_bin: str = Field(default="")
    antigravity_bin: str = Field(default="")
    #: Where each CLI keeps its own configuration and credentials, when it is
    #: *not* the CLI's own default. Empty means "say nothing and let the CLI
    #: find its own credentials", which is the only correct default: setting
    #: CLAUDE_CONFIG_DIR at all makes Claude Code use file-based credentials in
    #: that directory instead of the macOS Keychain, so passing even the
    #: documented default path turns a signed-in user into a signed-out one.
    #: Set these only to point Neo at a genuinely different profile.
    claude_config_dir: str = Field(default="")
    codex_home: str = Field(default="")
    #: Per-process wall clock for one external step. Generous because a real
    #: coding task is not a chat completion: the CLI reads, edits, runs tests and
    #: iterates. This bounds a single step; the session-level ceiling for a whole
    #: chain is derived from it in ``agent_core.service``.
    external_agent_timeout_seconds: int = Field(default=3600, ge=60, le=86_400)
    #: How many external runs may be in flight at once, on top of the global
    #: turn cap. One by default: each is a full coding agent that will happily
    #: saturate the machine, and two at once mostly makes both slower.
    max_concurrent_external_turns: int = Field(default=1, ge=1, le=5)
    #: The first of the two gates on unsafe CLI flags
    #: (``--dangerously-skip-permissions``,
    #: ``--dangerously-bypass-approvals-and-sandbox``). The second is a per-repo
    #: opt-in. Both must be true; either one alone does nothing.
    external_agent_allow_unsafe: bool = Field(default=False)
    # Reasoning models spend part of this budget thinking before they emit any answer:
    # gemma4 uses ~550 tokens on reasoning alone, so a 512 budget hit the cap before
    # writing a word and every retry repeated it.
    #: How long Ollama keeps a model resident after a request. Its own default
    #: is 5 minutes, which is shorter than the gap between two chats -- so the
    #: model is evicted and the next message pays a full cold load (seconds for
    #: a small model, minutes for a large one). That cost lands on whoever
    #: starts a new conversation, which is exactly when it is least expected.
    ollama_keep_alive: str = Field(default="30m")
    #: The built-in llama.cpp engine ("native" provider). Off until its compatibility
    #: and reliability have been demonstrated; nothing starts it while this is off.
    native_runtime_enabled: bool = Field(default=False)
    #: Machine-level home for the engine and its models. Empty means the platform's
    #: application-data folder (``~/Library/Application Support/Neo`` on macOS,
    #: ``%LOCALAPPDATA%\Neo`` on Windows, ``$XDG_DATA_HOME/neo`` elsewhere). Never
    #: per profile: one engine and one copy of each model serve every profile.
    native_home: str = Field(default="")
    #: How long an engine instance nobody is using stays loaded (same as Ollama's).
    native_keep_alive: str = Field(default="30m")
    #: Developer override: run this ``llama-server`` instead of the pinned, verified
    #: one. Reported as unverified everywhere it shows.
    native_runtime_path: str = Field(default="")
    #: Confine the engine with the platform's sandbox where Neo has one (macOS:
    #: Seatbelt; Linux: Landlock; Windows: low integrity). Turning it off is shown as
    #: reduced protection, never hidden.
    native_sandbox: bool = Field(default=True)
    #: Where the engine runs models: ``auto`` (Apple Silicon and separate graphics
    #: cards: the GPU; built-in graphics: the processor unless the speed check found
    #: them faster), ``gpu`` or ``cpu``.
    native_device: str = Field(default="auto")
    #: macOS: after an engine install, let the verified engine binary compile its GPU
    #: programs once into the system's cache, with no model and no network, so that
    #: confined launches can read them instead of compiling for seconds each time.
    native_metal_cache_fill: bool = Field(default=True)
    #: Neo's engine: keep what it has read of a new chat's instructions in a file, so it
    #: need not read them again after a restart. Nothing about the user is in it.
    native_saved_prompt: bool = Field(default=True)
    chat_num_predict: int = Field(default=2048)
    chat_history_turns: int = Field(default=8, ge=1, le=24)
    #: The history a prompt replays starts on a multiple of this many messages
    #: (0 means ``chat_history_turns``), so its start stays fixed for several
    #: turns and a runtime with prefix caching re-reads only the newest exchange.
    #: The window then holds up to this many messages beyond the latest
    #: ``chat_history_turns``, never fewer than those.
    chat_history_block: int = Field(default=0, ge=0, le=24)
    #: The most tokens those extra older messages may add. Past it the window
    #: moves on to the next edge, so a long paste does not ride along.
    chat_history_extra_tokens: int = Field(default=1500, ge=0, le=16384)
    #: The default for a profile that has not chosen in Settings: ``auto``
    #: measures this machine, ``light`` and ``full`` fix the tier. A profile's
    #: own choice always wins.
    performance_mode: Literal["auto", "light", "full"] = "auto"
    #: Output cap for the small structured calls a turn makes before it answers
    #: (routing, query planning, place checks). They never reason, so this only
    #: has to fit their JSON; it is a ceiling, not a target.
    chat_helper_num_predict: int = Field(default=512, ge=64, le=4096)
    #: The calendar extractor writes the largest JSON of any helper (a full
    #: event draft with recurrence), so it gets its own, larger ceiling.
    chat_calendar_helper_num_predict: int = Field(default=768, ge=64, le=4096)
    #: Extra output allowance when an answer reasons first. Reasoning tokens
    #: count against the same limit as the answer, so without this the answer is
    #: what gets cut off.
    chat_thinking_headroom_tokens: int = Field(default=1024, ge=0, le=8192)
    #: "on" keeps whatever context size the local runtime already has loaded when
    #: it is larger than a request needs, instead of reloading the model at a
    #: smaller size. "off" sizes every request on its own.
    ollama_context_reuse: Literal["on", "off"] = Field(default="on")
    #: Load the chat model before the first message of a session, for local
    #: providers, so that message does not pay the cold start.
    chat_model_warmup: bool = Field(default=True)
    llm_config_path: str = Field(default="neo_llms.json")
    workspace_files_dir: str = Field(default="data/workspace_files")
    workspace_repos_dir: str = Field(default="data/workspace_repos")
    #: Where installed skills live, one directory per skill. Per profile like
    #: the rest of these: a skill is something the user added, not something the
    #: installation ships, so two accounts sharing a machine do not share a
    #: library -- and one of them removing a skill cannot empty the other's.
    skills_dir: str = Field(default="data/skills")
    #: Colon-separated absolute directories under which a folder may be attached
    #: live -- that is, with the agent editing the user's own files rather than a
    #: copy. Empty means "wherever ``validate_repo_root`` already allows", which
    #: is what you want when Neo runs on the host and every path is real. In a
    #: container only the bind mount is reachable, so it is set to that mount and
    #: becomes a genuine restriction.
    workspace_live_roots: str = Field(default="")
    #: The host directory that ``workspace_live_roots`` is a mount *of*, when Neo
    #: is containerised. Display only: the API keeps speaking container paths, and
    #: this is what lets the folder picker show ``~/Desktop`` for what the server
    #: knows as ``/workspace/Desktop``. Empty when Neo runs on the host, where the
    #: two are already the same path.
    workspace_host_root: str = Field(default="")
    frontend_dir: str = Field(default="app/static")
    workspace_repo_max_files: int = Field(default=500, ge=1)
    workspace_repo_max_total_bytes: int = Field(default=25 * 1024 * 1024, ge=1)
    workspace_repo_max_file_bytes: int = Field(default=1024 * 1024, ge=1)
    workspace_file_max_bytes: int = Field(default=5 * 1024 * 1024, ge=1)
    workspace_extracted_text_max_chars: int = Field(default=500_000, ge=1)
    gallery_thumbnails_dir: str = Field(default="data/gallery_thumbnails")
    #: Images get their own ceiling: a retina screenshot routinely clears the
    #: 5 MiB that is generous for a source file, and refusing it would make the
    #: gallery useless for exactly the case it exists to serve.
    gallery_image_max_bytes: int = Field(default=20 * 1024 * 1024, ge=1)
    gallery_thumbnail_max_px: int = Field(default=512, ge=32, le=4096)
    #: What the describer sends the vision model. Full resolution costs minutes
    #: per image on a laptop and buys nothing: the caption and the on-screen text
    #: both survive the downscale.
    gallery_describe_max_px: int = Field(default=1024, ge=128, le=4096)
    gallery_semantic_weight: float = Field(default=0.35, ge=0, le=1)
    gallery_min_score: float = Field(default=0.12, ge=0, le=1)
    #: Cosine similarity below which a semantic hit is treated as no hit.
    #: An embedder scores almost any two strings above zero, so without a
    #: floor the ranker's fail-closed check passes everything it indexed.
    gallery_semantic_floor: float = Field(default=0.45, ge=0, le=1)
    #: Default for the gallery's duplicate policy. A profile that has set
    #: the toggle overrides this; it only decides what a fresh profile does.
    gallery_allow_duplicates: bool = False
    gallery_auto_describe: bool = Field(default=True)
    vision_model: str = Field(default="qwen2.5vl:7b")
    vision_timeout_seconds: int = Field(default=60, ge=1, le=600)
    simple_chat_num_predict: int = Field(default=1024)
    default_timezone: str = Field(default="UTC")
    memory_enabled: bool = Field(default=True)
    memory_extraction_enabled: bool = Field(default=True)
    memory_semantic_recall_enabled: bool = Field(default=True)
    memory_index_worker_enabled: bool = Field(default=True)
    memory_incognito: bool = Field(default=False)
    memory_extraction_two_stage: bool = Field(default=True)
    memory_extraction_provider: str = Field(default="ollama")
    memory_extraction_endpoint: str = Field(default="")
    memory_extraction_model: str = Field(default="")
    memory_extraction_connect_timeout_seconds: int = Field(default=5, ge=1, le=60)
    memory_extraction_response_timeout_seconds: int = Field(default=120, ge=1, le=600)
    memory_extraction_warmup_timeout_seconds: int = Field(default=300, ge=1, le=900)
    memory_ollama_request_mode: str = Field(default="auto")
    memory_extraction_max_input_chars: int = Field(default=12_000, ge=500, le=50_000)
    memory_recall_max_records: int = Field(default=5, ge=1, le=20)
    memory_recall_max_chars: int = Field(default=2400, ge=200, le=12000)
    memory_recall_min_score: float = Field(default=0.18, ge=0, le=1)
    # When enabled, a recognised personal question is answered from memory with a
    # fixed sentence and the model never runs.  It is off by default so recalled
    # memory is given to the model as context and the model decides whether to
    # use it, search, or answer from its own knowledge.
    memory_direct_answer_enabled: bool = Field(default=False)
    memory_worker_lease_seconds: int = Field(default=60, ge=5, le=3600)
    memory_worker_batch_size: int = Field(default=25, ge=1, le=500)
    memory_worker_poll_seconds: float = Field(default=2, ge=0.1, le=300)
    memory_retry_max_attempts: int = Field(default=5, ge=1, le=100)
    memory_dead_letter_threshold: int | None = Field(default=None, ge=1, le=100)
    memory_retry_base_seconds: int = Field(default=5, ge=1, le=3600)
    memory_retry_max_seconds: int = Field(default=300, ge=1, le=86400)
    memory_retry_jitter_seconds: int = Field(default=0, ge=0, le=3600)
    memory_fts_candidate_limit: int = Field(default=50, ge=1, le=500)
    memory_vector_candidate_limit: int = Field(default=50, ge=1, le=500)
    memory_semantic_weight: float = Field(default=0.35, ge=0, le=1)
    memory_semantic_cap: float = Field(default=1, ge=0, le=1)
    # Cosine similarity at which a new candidate is treated as a restatement of
    # an existing memory rather than a second one.  Deliberately high: merging
    # two genuinely different facts loses data, while missing a duplicate only
    # leaves the store as it was before this check existed.
    memory_semantic_duplicate_threshold: float = Field(default=0.93, ge=0, le=1)
    memory_query_embedding_timeout_seconds: int = Field(default=5, ge=1, le=60)
    memory_index_embedding_timeout_seconds: int = Field(default=30, ge=1, le=300)
    memory_provider_cooldown_seconds: int = Field(default=60, ge=1, le=3600)
    memory_reconciliation_batch_size: int = Field(default=250, ge=1, le=5000)
    memory_alert_oldest_pending_seconds: int = Field(default=900, ge=1)
    memory_alert_dead_letter_count: int = Field(default=1, ge=0)
    memory_alert_min_coverage_ratio: float = Field(default=0.95, ge=0, le=1)
    memory_alert_consecutive_provider_failures: int = Field(default=3, ge=1)
    memory_alert_stale_ghost_rate: float = Field(default=0.05, ge=0, le=1)
    memory_alert_lease_expiration_rate: float = Field(default=0.1, ge=0, le=1)
    memory_embedding_model: str = Field(default="nomic-embed-text:latest")
    memory_embedding_provider: str = Field(default="ollama")
    memory_embedding_version: str = Field(default="1")
    memory_embedding_dimension: int = Field(default=768, ge=1, le=65536)
    embedding_provider: str = Field(default="ollama")
    embedding_model: str = Field(default="nomic-embed-text:latest")
    #: For the embedding route (gallery and research); memory has its own two above.
    embedding_timeout_seconds: int = Field(default=30)
    max_semantic_candidates: int = Field(default=50)
    semantic_similarity_threshold: float = Field(default=0.55)
    hybrid_fts_weight: float = Field(default=1.4)
    hybrid_semantic_weight: float = Field(default=2.0)
    hybrid_slot_weight: float = Field(default=3.0)
    hybrid_importance_weight: float = Field(default=0.05)
    web_search_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("WEB_SEARCH_ENABLED", "NEO_WEB_SEARCH_ENABLED"),
    )
    # The same chain the Docker image ships: Neo's built-in SearXNG, then providers that need
    # no key or install. A local run used to default to "disabled", so research on any fresh
    # install outside Docker planned for minutes and then had nothing to search. A built-in
    # SearXNG that is not installed reports an error and the chain falls through to the next.
    web_search_provider: str = Field(
        default="searxng",
        validation_alias=AliasChoices(
            "NEO_SEARCH_PROVIDER",
            "SEARCH_PROVIDER",
            "WEB_SEARCH_PROVIDER",
            "NEO_WEB_SEARCH_PROVIDER",
        ),
    )
    searxng_instance: str = Field(
        default="http://localhost:8080",
        validation_alias=AliasChoices(
            "NEO_SEARXNG_URL",
            "SEARXNG_URL",
            "SEARXNG_INSTANCE",
            "NEO_SEARXNG_INSTANCE",
        ),
    )
    # The embedded SearXNG provider imports searx.webapp from this tree rather
    # than talking to a container. Absent by default: scripts/setup_searxng.py
    # fetches it, and without it the provider reports itself unavailable and the
    # fallback chain takes over.
    searxng_source_dir: str = Field(
        default="data/searxng",
        validation_alias=AliasChoices(
            "NEO_SEARXNG_SOURCE_DIR",
            "SEARXNG_SOURCE_DIR",
        ),
    )
    searxng_settings_path: str = Field(
        default="docker/searxng/settings.yml",
        validation_alias=AliasChoices(
            "NEO_SEARXNG_SETTINGS_PATH",
            "SEARXNG_SETTINGS_PATH",
        ),
    )
    # Whether Neo installs its built-in SearXNG by itself on first start when it is missing.
    searxng_auto_install: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "NEO_SEARXNG_AUTO_INSTALL",
            "SEARXNG_AUTO_INSTALL",
        ),
    )
    web_search_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("WEB_SEARCH_API_KEY", "NEO_WEB_SEARCH_API_KEY"),
    )
    web_search_fallback_providers: str = Field(
        default="duckduckgo,bing_html",
        validation_alias=AliasChoices(
            "WEB_SEARCH_FALLBACK_PROVIDERS",
            "NEO_WEB_SEARCH_FALLBACK_PROVIDERS",
        ),
    )
    #: Try Wikipedia's search API after every configured provider has failed.
    #: It needs no key and is published for programs, so it still answers on
    #: networks that block or degrade the scraped general web providers. It is
    #: also asked beside Neo's own searches when a question is for a single fact.
    web_search_wikipedia_fallback: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "WEB_SEARCH_WIKIPEDIA_FALLBACK",
            "NEO_WEB_SEARCH_WIKIPEDIA_FALLBACK",
        ),
    )
    tavily_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("TAVILY_API_KEY", "NEO_TAVILY_API_KEY"),
    )
    brave_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("BRAVE_API_KEY", "NEO_BRAVE_API_KEY", "DATA_BRAVE_API_KEY"),
    )
    serper_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SERPER_API_KEY", "NEO_SERPER_API_KEY"),
    )
    web_search_max_results: int = Field(
        default=5,
        ge=1,
        le=10,
        validation_alias=AliasChoices("WEB_SEARCH_MAX_RESULTS", "NEO_WEB_SEARCH_MAX_RESULTS"),
    )
    web_fetch_max_pages: int = Field(
        default=3,
        ge=0,
        le=5,
        validation_alias=AliasChoices("WEB_FETCH_MAX_PAGES", "NEO_WEB_FETCH_MAX_PAGES"),
    )
    #: Research depth for High effort, once a turn has decided to search. Low
    #: uses the three settings above; routing is the same for both.
    web_search_max_results_high: int = Field(default=8, ge=1, le=10)
    web_fetch_max_pages_high: int = Field(default=5, ge=0, le=5)
    web_context_max_tokens_high: int = Field(default=2000, ge=200, le=6000)
    #: Most searches one web turn may run, per effort. A second search runs only when the
    #: plan names a distinct need the first results do not cover and time remains, by one
    #: policy for both efforts; these only cap it. 1 turns second searches off, and is the
    #: default: measured on 2026-10-21 it ran on 13% of web turns but only about a quarter
    #: of those answers cited anything it alone found, below the bar set before measuring.
    web_search_max_queries: int = Field(default=1, ge=1, le=2)
    web_search_max_queries_high: int = Field(default=1, ge=1, le=2)
    web_fetch_timeout_seconds: float = Field(
        default=8.0,
        gt=0,
        le=30,
        validation_alias=AliasChoices(
            "WEB_FETCH_TIMEOUT_SECONDS",
            "NEO_WEB_FETCH_TIMEOUT_SECONDS",
        ),
    )
    web_fetch_max_bytes: int = Field(
        default=1_000_000,
        ge=10_000,
        le=5_000_000,
        validation_alias=AliasChoices("WEB_FETCH_MAX_BYTES", "NEO_WEB_FETCH_MAX_BYTES"),
    )
    web_search_user_agent: str = Field(
        default="Neo/1.0 local personal assistant (+https://localhost)",
        validation_alias=AliasChoices("WEB_SEARCH_USER_AGENT", "NEO_WEB_SEARCH_USER_AGENT"),
    )
    web_context_max_tokens: int = Field(
        default=1200,
        ge=200,
        le=4000,
        validation_alias=AliasChoices("WEB_CONTEXT_MAX_TOKENS", "NEO_WEB_CONTEXT_MAX_TOKENS"),
    )
    web_cache_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("WEB_CACHE_ENABLED", "NEO_WEB_CACHE_ENABLED"),
    )
    #: Says it is Neo and nothing else. It used to claim to be Chrome as well, and Wikipedia
    #: refused that as a disguised robot in most research runs, while serving the plain name.
    research_fetch_user_agent: str = Field(
        default="Neo/1.0 local personal assistant (+https://localhost)",
        validation_alias=AliasChoices(
            "RESEARCH_FETCH_USER_AGENT", "NEO_RESEARCH_FETCH_USER_AGENT"
        ),
    )
    research_fetch_timeout_seconds: float = Field(
        default=12.0,
        gt=0,
        le=30,
        validation_alias=AliasChoices(
            "RESEARCH_FETCH_TIMEOUT_SECONDS",
            "NEO_RESEARCH_FETCH_TIMEOUT_SECONDS",
        ),
    )
    research_max_fetch_workers: int = Field(
        default=4,
        ge=1,
        le=8,
        validation_alias=AliasChoices(
            "RESEARCH_MAX_FETCH_WORKERS",
            "NEO_RESEARCH_MAX_FETCH_WORKERS",
        ),
    )
    research_fetch_retries: int = Field(
        default=1,
        ge=0,
        le=3,
        validation_alias=AliasChoices(
            "RESEARCH_FETCH_RETRIES",
            "NEO_RESEARCH_FETCH_RETRIES",
        ),
    )

    # -- Voice input ---------------------------------------------------------
    #: Speech-to-text runs locally through faster-whisper, which is an optional
    #: extra. Everything here has a working default, so a machine that installed
    #: it needs no configuration at all; a machine that did not reports the
    #: microphone as unavailable and carries on.
    voice_enabled: bool = Field(default=True)
    voice_provider: str = Field(default="faster_whisper")
    #: ``small`` is the honest floor that fits anywhere. The settings screen
    #: recommends a larger model when the machine scan says there is room.
    voice_model: str = Field(default="small")
    #: Pinned rather than auto-detected. Detection runs on the first window only
    #: and is unreliable on short or quiet audio, and when it guesses wrong
    #: Whisper does not mislabel the text -- it transliterates, producing fluent
    #: nonsense. Empty means detect, which is opt-in.
    voice_language: str = Field(default="en")
    #: "auto" resolves to cuda/float16 where there is a CUDA device and
    #: cpu/int8 everywhere else, Apple Silicon included: CTranslate2 has no
    #: Metal backend, so there is no third answer to pick.
    voice_device: str = Field(default="auto")
    voice_compute_type: str = Field(default="auto")
    #: 0 means half the cores, capped at eight. A local language model is
    #: usually running on the same machine and dictation must not starve it.
    voice_cpu_threads: int = Field(default=0, ge=0, le=64)
    #: Empty means ``<base data dir>/voice-models``. Deliberately machine-level:
    #: ``data_dir`` is rewritten per profile inside a request, so a path built
    #: from it would download the same gigabyte once per profile.
    voice_model_dir: str = Field(default="")
    #: Five minutes is far more than a chat message needs, and it is what keeps
    #: the in-memory audio buffers trivially bounded at ~10 MB per session.
    voice_max_seconds: int = Field(default=300, ge=5, le=1800)
    #: Give the memory back when dictation has been idle. 0 keeps it loaded.
    voice_idle_unload_seconds: int = Field(default=900, ge=0)

    #: OAuth client for the built-in one-click Google connection. Neo registers one
    #: "Desktop app" client and ships both halves: per RFC 8252 section 8.5 a native
    #: app's client secret is a public identifier rather than a secret, which is why
    #: PKCE and not confidentiality is what secures the flow. Empty means no built-in
    #: client is configured, and Connected Accounts offers the bring-your-own path
    #: instead of a Connect button -- the way voice reports itself unavailable rather
    #: than erroring when its optional extra is missing.
    google_oauth_client_id: str = Field(default="")
    google_oauth_client_secret: str = Field(default="")
    #: Base64url of exactly 32 bytes, sealing every stored OAuth token. Deliberately
    #: machine-level rather than per-profile: the vault's ``scoped_aad`` already keeps
    #: one profile's ciphertext unreadable by another, and a key derived from profile
    #: credentials would be orphaned by an ordinary password change, silently costing
    #: the user every connected account. Empty falls back to the key file below.
    connector_master_key: str = Field(default="")
    #: Where that key is generated and read when ``connector_master_key`` is unset.
    #: Empty means ``<profiles root>/.neo-connector-master-key``. The Dockerfile
    #: already points NEO_CONNECTOR_MASTER_KEY_FILE at /app/data so the key survives
    #: a container rebuild; losing it means every account has to be reconnected.
    connector_master_key_file: str = Field(default="")
    #: Where a provider sends the user back after they approve or refuse. A
    #: registered constant rather than something derived from the incoming
    #: request: providers match this string exactly against the value registered
    #: with them, so deriving it from a Host header would break the moment Neo
    #: sat behind a proxy, ran on another port, or was reached by a different
    #: spelling of loopback. Plain HTTP is correct here -- the request never
    #: leaves the machine, which is why it is the redirect Google recommends for
    #: desktop clients.
    integration_oauth_redirect_uri: str = Field(
        default="http://127.0.0.1:8000/api/integrations/oauth/callback"
    )
    #: Extra ``Host`` values this installation answers to, comma-separated. The
    #: loopback spellings are always accepted; this is for a deployment reached by
    #: its own hostname through a reverse proxy. Everything else is refused, which
    #: is what stops a web page from pointing its own domain at 127.0.0.1 and
    #: talking to Neo with the browser's cookies attached.
    trusted_hosts: str = Field(default="")
    #: Extra hosts a provider key from the server environment may be sent to, as
    #: ``ENV_NAME=host`` pairs separated by commas. The conventional names already
    #: map to their providers' own hosts (``llm_registry.key_policy``); this is for
    #: a self-hosted endpoint the operator trusts with that key.
    provider_key_hosts: str = Field(default="")
    #: Mark the session and CSRF cookies ``Secure``. Turn on when Neo is reached
    #: through an HTTPS reverse proxy; leave off for plain-HTTP loopback use.
    cookie_secure: bool = Field(default=False)
    #: Whether Codex may be handed its OAuth **refresh** token.
    #:
    #: Off, and it has to be: measured on this machine, Codex authenticates by
    #: refreshing at startup, so a run given only an access token is refused by the
    #: API (401). The only way to make it work is to put the refresh token inside the
    #: run's own home directory -- which the run can read, because it has to. A
    #: refresh token mints new access tokens indefinitely, so a single compromised
    #: Codex run would hold the user's OpenAI account until they revoked it by hand.
    #:
    #: Claude Code needs no such thing: it accepts an access token directly, so its
    #: refresh token never leaves the keychain. This is a difference between the two
    #: products, not a choice Neo made, and it is left to the user rather than
    #: decided for them -- with Codex refused until they decide.
    codex_allow_refresh_token_handoff: bool = Field(default=False)

    @model_validator(mode="after")
    def apply_data_directory(self) -> "Settings":
        fields_set = self.model_fields_set
        if "default_model" not in fields_set:
            self.default_model = self.chat_model
        if "web_search_enabled" not in fields_set:
            self.web_search_enabled = self.web_search_provider != "disabled"
        if self.data_dir:
            data_root = Path(self.data_dir).expanduser().resolve()
            data_root.mkdir(parents=True, exist_ok=True)
            if "database_url" not in fields_set:
                self.database_url = f"sqlite:///{data_root / 'neo.db'}"
            if "workspace_files_dir" not in fields_set:
                self.workspace_files_dir = str(data_root / "workspace_files")
            if "gallery_thumbnails_dir" not in fields_set:
                self.gallery_thumbnails_dir = str(data_root / "gallery_thumbnails")
            if "workspace_repos_dir" not in fields_set:
                self.workspace_repos_dir = str(data_root / "workspace_repos")
            if "skills_dir" not in fields_set:
                self.skills_dir = str(data_root / "skills")
            if "llm_config_path" not in fields_set:
                self.llm_config_path = str(data_root / "neo_llms.json")
        self._anchor_relative_defaults(fields_set)
        return self

    def _anchor_relative_defaults(self, fields_set: set[str]) -> None:
        """Resolve the relative defaults against the install directory, not the cwd.

        Read against the working directory, they named a different place for every
        folder Neo was started from: a second base database and a second set of
        workspace files appeared wherever it was launched, while profiles and the
        isolation roots were already anchored at the install. Values set explicitly
        are left as given.
        """

        from app.core.paths import install_root

        root = install_root()
        if "database_url" not in fields_set and self.database_url.startswith("sqlite:///"):
            location = self.database_url.removeprefix("sqlite:///")
            if location != ":memory:" and not Path(location).is_absolute():
                self.database_url = f"sqlite:///{root / location}"
        for name in _RELATIVE_PATH_DEFAULTS:
            value = getattr(self, name)
            if name not in fields_set and value and not Path(value).is_absolute():
                setattr(self, name, str(root / value))


@lru_cache
def _base_settings() -> Settings:
    return Settings()


def _workspaces_root() -> Path:
    """The code-only root that managed workspace copies live under."""

    base = _base_settings()
    if base.data_dir:
        return Path(base.data_dir).expanduser().resolve() / "workspaces"
    url = base.database_url
    if url.startswith("sqlite:///"):
        candidate = Path(url.removeprefix("sqlite:///")).expanduser()
        if not candidate.is_absolute():
            from app.core.paths import install_root

            candidate = install_root() / candidate
        return candidate.resolve().parent / "workspaces"
    from app.core.paths import install_root

    return (install_root() / "data" / "workspaces").resolve()


def get_settings() -> Settings:
    """Return settings for the current profile, or the app defaults outside a session."""

    settings = _base_settings()
    profile_database_url = active_profile_database_url.get()
    if profile_database_url is None:
        return settings
    storage_dir = active_profile_storage_dir.get()
    updates: dict[str, str] = {"database_url": profile_database_url}
    if storage_dir:
        root = Path(storage_dir)
        updates.update(
            {
                "data_dir": str(root),
                "workspace_files_dir": str(root / "workspace_files"),
                "gallery_thumbnails_dir": str(root / "gallery_thumbnails"),
                # Deliberately *not* under the profile's own storage directory.
                # A managed workspace holds the user's code and is handed to an
                # agent; private storage is denied to agents wholesale, so a
                # workspace in there is a workspace no run can open -- and
                # carving a hole for it would expose everything beside it. It
                # lives in a code-only root instead, one directory per profile.
                "workspace_repos_dir": str(_workspaces_root() / root.name),
                "skills_dir": str(root / "skills"),
                "llm_config_path": str(root / "neo_llms.json"),
            }
        )
    # The profile's own web-search choices, where it has made any. Imported here
    # because the preferences store reads its database through these settings.
    from app.services import search_prefs

    updates.update(search_prefs.overlay())
    return settings.model_copy(update=updates)


def get_base_settings() -> Settings:
    """Return process-wide paths, regardless of the active profile context."""

    return _base_settings()


# Keep the public cache-reset hook used by the test suite and CLI setup code.
get_settings.cache_clear = _base_settings.cache_clear  # type: ignore[attr-defined]
