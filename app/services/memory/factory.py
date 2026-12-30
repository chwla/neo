from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from threading import Lock, Thread

import requests

from app.core.config import get_settings
from app.db.memory_migrations import upgrade_memory
from app.db.session import build_engine
from app.models.memory import MemoryRecord
from app.services.agent_core.types import EXTERNAL_EXECUTORS
from app.services.llm_registry.engines import engine_traits
from app.services.memory import keyring as memory_keyring
from app.services.memory.adapters import (
    ChatMemoryAdapter,
    GenericMemoryAdapter,
    MemoryAdapterContext,
)
from app.services.memory.chat_model_extraction import online_reader
from app.services.memory.coding_app_extraction import coding_app_reader
from app.services.memory.contracts import ActorKind, EvidenceSpan, SourceKind
from app.services.memory.coordinator import MemoryExecutionContext, MemoryMutationCoordinator
from app.services.memory.crypto import EncryptedValue
from app.services.memory.extraction import (
    ExtractionModelProvider,
    OllamaCapabilities,
    OllamaRequestMode,
    build_extraction_model_provider,
    probe_ollama_provider,
)
from app.services.memory.extraction_coordinator import MemoryExtractionCoordinator
from app.services.memory.keyring_crypto import KeyringMemoryCrypto
from app.services.memory.native_extraction import (
    NativeExtractionProvider,
    native_extraction_model,
    with_chat_model,
)
from app.services.memory.runtime import build_semantic_duplicate_finder
from app.services.memory.settings import MemorySettings
from app.services.profile_accounts import (
    database_identity_for_profile,
    database_url_for,
    memory_key_material_for_profile,
    profile_storage_dir,
)


@dataclass(frozen=True)
class MemoryRuntime:
    profile: dict
    settings: MemorySettings
    coordinator: MemoryMutationCoordinator
    adapter: GenericMemoryAdapter
    chat_adapter: ChatMemoryAdapter
    extraction: MemoryExtractionCoordinator

    @property
    def execution(self) -> MemoryExecutionContext:
        profile_id = str(self.profile["id"])
        guest = bool(self.profile.get("is_guest"))
        return MemoryExecutionContext(
            owner_id=str(self.profile["owner_id"]),
            database_identity=database_identity_for_profile(profile_id, guest=guest),
            database_url=database_url_for(profile_id, guest=guest),
            profile_id=profile_id,
            is_guest=guest,
            is_incognito=bool(self.profile.get("incognito")),
            memory_enabled=self.settings.enabled,
        )

    def context(
        self,
        *,
        source_kind: SourceKind,
        source_id: str | None,
        request_id: str,
        conversation_id: str | None = None,
        message_id: str | None = None,
        session_id: str | None = None,
        observed_at: datetime | None = None,
        evidence: tuple[EvidenceSpan, ...] = (),
    ) -> MemoryAdapterContext:
        return MemoryAdapterContext(
            execution=self.execution,
            actor_kind=ActorKind.USER,
            actor_id=str(self.profile["id"]),
            source_kind=source_kind,
            source_id=source_id,
            request_id=request_id,
            session_id=session_id,
            conversation_id=conversation_id,
            message_id=message_id,
            observed_at=observed_at,
            evidence=evidence,
        )


_verified_memory_schemas: set[tuple[str, str, str]] = set()
_verified_memory_schemas_lock = Lock()

_EXTRACTION_LOG = logging.getLogger("neo.memory.extraction")
_negotiated_ollama_modes: dict[tuple[str, str], tuple[OllamaRequestMode, object | None]] = {}
_negotiated_ollama_lock = Lock()
#: Endpoint/model pairs whose probe is already running, so a burst of turns
#: starts one background negotiation between them rather than one each.
_probing_ollama_keys: set[tuple[str, str]] = set()


def _capability_cache_path() -> Path | None:
    """Where the negotiated mode is remembered between processes.

    Resolved the same way the profile store is (``profile_accounts._root``):
    ``data_dir`` when set, otherwise beside the configured SQLite database.
    ``data_dir`` alone is not enough -- it is unset in an ordinary local run,
    which would leave the cache with nowhere to write and the probe running
    on every restart exactly as before.

    ``None`` only when there is genuinely nowhere durable, in which case the
    in-process cache is the only one and behaviour is what it was.
    """
    settings = get_settings()
    directory: Path | None = None
    if settings.data_dir:
        directory = Path(settings.data_dir).expanduser()
    else:
        database_url = settings.database_url or ""
        if database_url.startswith("sqlite:///"):
            directory = Path(database_url.removeprefix("sqlite:///")).expanduser().parent
    if directory is None:
        return None
    # Resolved so a relative database URL (the default) does not scatter the
    # cache wherever the process happens to be started from, and kept beside
    # the profile store rather than loose in the working tree.
    try:
        directory = (directory.resolve() / "profiles").expanduser()
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return directory / "ollama_capabilities.json"


def _ollama_build_id(endpoint: str) -> str:
    """The Ollama build the answer was negotiated against, best effort.

    A rebuilt or upgraded server can genuinely accept different formats, so
    the version is part of the cache key. An unreachable server returns "" --
    which simply means the stored answer is reused, and reusing a slightly
    stale mode is a far smaller problem than re-running the probe.
    """
    # The configured endpoint is the chat URL itself, so the version lives a
    # level up -- asking `<endpoint>/api/version` always 404s and silently
    # recorded an empty build, which would never invalidate on an upgrade.
    root = endpoint.rstrip("/")
    for suffix in ("/api/chat", "/api/generate"):
        if root.endswith(suffix):
            root = root[: -len(suffix)]
            break
    try:
        response = requests.get(f"{root}/api/version", timeout=2)
        response.raise_for_status()
        return str(response.json().get("version") or "")
    except Exception:
        return ""


def _read_persisted_mode(
    key: tuple[str, str],
) -> tuple[OllamaRequestMode, object | None] | None:
    path = _capability_cache_path()
    if path is None or not path.exists():
        return None
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        entry = stored[f"{key[0]}|{key[1]}"]
        # Only a build we can actually read, and that actually differs,
        # invalidates the entry. An unreadable version is the *expected*
        # answer while a probe is saturating the server, and treating that as
        # staleness started another probe -- a loop that kept every turn slow.
        current = _ollama_build_id(key[0])
        recorded = entry.get("build")
        if current and recorded and recorded != current:
            return None
        mode = OllamaRequestMode(entry["mode"])
        fields = entry.get("capabilities")
        return mode, (OllamaCapabilities(**fields) if fields else None)
    except Exception:
        # A corrupt or unreadable cache must never be worse than no cache.
        return None


def _write_persisted_mode(
    key: tuple[str, str], resolved: tuple[OllamaRequestMode, object | None]
) -> None:
    path = _capability_cache_path()
    if path is None:
        return
    mode, capabilities = resolved
    try:
        stored = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(stored, dict):
            stored = {}
        stored[f"{key[0]}|{key[1]}"] = {
            "mode": mode.value,
            "build": _ollama_build_id(key[0]),
            "capabilities": asdict(capabilities) if is_dataclass(capabilities) else None,
        }
        path.write_text(json.dumps(stored, indent=2, sort_keys=True), encoding="utf-8")
    except Exception:
        # Losing the cache costs one probe next time; failing the turn costs
        # the user their message.
        _EXTRACTION_LOG.debug("ollama_capability_cache_write_failed", exc_info=True)


def _resolve_ollama_request_mode(
    settings: MemorySettings,
) -> tuple[OllamaRequestMode, object | None]:
    """Choose the request format the configured Ollama build actually accepts.

    ``auto`` previously collapsed to ``ollama_schema`` and the capability probe
    was never run, so a server that rejects JSON-schema ``format`` (returning
    HTTP 400 ``failed to parse grammar``) failed *every* model-backed extraction
    silently.  Probe once per endpoint/model and reuse the answer; an explicitly
    configured mode is still honoured exactly as written.

    The probe itself is slow enough that *when* it runs matters as much as
    whether it does, so it never runs here: the first caller gets JSON mode --
    the same answer an inconclusive probe yields -- and the real negotiation
    happens on a background thread, persisted so it is paid once per machine
    rather than once per process.
    """

    configured = settings.ollama_request_mode
    if configured == "ollama_json":
        return OllamaRequestMode.JSON, None
    if configured == "ollama_schema":
        return OllamaRequestMode.SCHEMA, None
    if settings.extraction_provider != "ollama":
        return OllamaRequestMode.SCHEMA, None

    key = (settings.extraction_endpoint, settings.extraction_model)
    cached = _negotiated_ollama_modes.get(key)
    if cached is not None:
        return cached
    with _negotiated_ollama_lock:
        existing = _negotiated_ollama_modes.get(key)
        if existing is not None:
            return existing
        # Six sequential model calls, a 300s warmup budget, and this lock
        # held throughout. A stack dump of a stalled server found exactly
        # this on the critical path of a bare "hi", with every concurrent
        # turn queued behind it.
        #
        # Nothing about answering the user depends on the result: it decides
        # how a *later* memory extraction frames its request, and JSON mode
        # is already the documented fallback whenever the probe is
        # inconclusive. So the caller gets that fallback now and the
        # negotiation happens off the reply path, once per machine.
        persisted = _read_persisted_mode(key)
        if persisted is not None:
            _negotiated_ollama_modes[key] = persisted
            return persisted
        should_start = key not in _probing_ollama_keys
        if should_start:
            _probing_ollama_keys.add(key)
    if should_start:
        _start_background_probe(settings, key)
    return OllamaRequestMode.JSON, None


def _start_background_probe(settings: MemorySettings, key: tuple[str, str]) -> None:
    """Negotiate the extraction format without anyone waiting on the answer."""

    def run() -> None:
        resolved: tuple[OllamaRequestMode, object | None] | None = None
        try:
            probe = probe_ollama_provider(
                settings.extraction_endpoint,
                model=settings.extraction_model,
                requested_mode=OllamaRequestMode.AUTO,
                connect_timeout_seconds=settings.extraction_connect_timeout_seconds,
                response_timeout_seconds=settings.extraction_response_timeout_seconds,
                warmup_timeout_seconds=settings.extraction_warmup_timeout_seconds,
            )
        except Exception:
            # An unreachable provider must not permanently pin a mode, so
            # this result is deliberately neither cached nor persisted.
            _EXTRACTION_LOG.exception("memory_extraction_capability_probe_failed")
        else:
            if probe.selected_request_mode is None:
                _EXTRACTION_LOG.warning(
                    "memory_extraction_capability_probe_inconclusive code=%s",
                    probe.sanitized_failure_code,
                )
            else:
                resolved = (probe.selected_request_mode, probe.capabilities)
                _EXTRACTION_LOG.info(
                    "memory_extraction_mode_negotiated mode=%s schema=%s json=%s",
                    probe.selected_request_mode.value,
                    probe.capabilities.schema_format_supported,
                    probe.capabilities.json_format_supported,
                )
        # Persist before clearing the in-flight marker, so "no longer
        # probing" means the answer is durable rather than merely decided --
        # otherwise a restart in that window probes all over again.
        if resolved is not None:
            _write_persisted_mode(key, resolved)
        with _negotiated_ollama_lock:
            _probing_ollama_keys.discard(key)
            if resolved is not None:
                _negotiated_ollama_modes[key] = resolved

    Thread(target=run, name="neo-ollama-capability-probe", daemon=True).start()


def _ensure_memory_schema(database_url: str, owner_id: str, database_identity: str) -> None:
    """Run the memory migration check once per process for each profile database.

    A runtime is built several times per chat turn, and each build otherwise
    created an engine and opened a write-capable connection to the very database
    the chat worker is writing to.  The schema cannot change underneath a running
    process, so verifying it once removes both the latency and that contention.
    The key includes the owner binding, so a database reached with a different
    identity is still validated rather than silently accepted.
    """

    key = (database_url, owner_id, database_identity)
    if key in _verified_memory_schemas:
        return
    with _verified_memory_schemas_lock:
        if key in _verified_memory_schemas:
            return
        engine = build_engine(database_url)
        try:
            upgrade_memory(
                engine,
                owner_id=owner_id,
                database_identity=database_identity,
            )
        finally:
            engine.dispose()
        _verified_memory_schemas.add(key)


def memory_crypto_for_profile(profile: dict) -> KeyringMemoryCrypto:
    """The crypto provider for one profile, backed by its keyring.

    Writes use the keyring's random active key. Reads and digest checks also try the
    legacy seed that used to be derived from the password hash, so records and
    tombstones written before the keyring existed stay readable and keep matching.

    On first use for an existing profile the keyring is created with that derived
    seed recorded as legacy, which is what makes the switch invisible: nothing is
    re-encrypted here, and no key the profile still needs is retired.

    A guest's seed never depended on a password (it comes from the owner id alone),
    so a guest keyring records it the same way and nothing is lost when the guest
    is discarded.
    """

    profile_id = str(profile["id"])
    guest = bool(profile.get("is_guest"))
    try:
        legacy_seed = memory_key_material_for_profile(profile_id, guest=guest)
    except Exception:  # a profile whose registry row has gone is not a reason to fail here
        legacy_seed = None
    ring = memory_keyring.ensure_keyring(
        profile_storage_dir(profile_id, guest=guest),
        legacy_seed=legacy_seed,
        legacy_source="derived:password_hash",
    )
    return KeyringMemoryCrypto(ring=ring)


def sensitive_reader(profile: dict) -> Callable[[MemoryRecord], str | None]:
    """Reads one sensitive memory for an answer on this computer; None if it cannot be read.

    The key is fetched for the first one, so nobody without such a memory waits for it.
    """

    crypto: KeyringMemoryCrypto | None = None

    def read(record: MemoryRecord) -> str | None:
        nonlocal crypto
        try:
            crypto = crypto or memory_crypto_for_profile(profile)
            return crypto.decrypt(
                EncryptedValue(
                    ciphertext=record.encrypted_display_payload,
                    algorithm=record.encryption_algorithm,
                    key_version=record.encryption_key_version,
                    nonce=record.display_nonce,
                    associated_data=record.encryption_aad,
                ),
                associated_data=record.encryption_aad,
            ).decode()
        except Exception:  # noqa: BLE001 - the answer goes on without it
            _EXTRACTION_LOG.warning("sensitive_memory_unreadable")
            return None

    return read


def _capabilities_before_negotiation(
    settings: MemorySettings, mode: OllamaRequestMode
) -> OllamaCapabilities | None:
    """What a request may ask for while the probe has not answered, or was never asked.

    Only whether to turn thinking off, which Ollama says at once without running the model.
    Left on, a reasoning model thinks through every extraction for a minute or more, and the
    next message cancels it before anything is saved. ``None`` keeps the plain fallback.
    """

    from app.services.llm import ollama_supports_thinking

    root = settings.extraction_endpoint.split("/api/", 1)[0].rstrip("/")
    if not ollama_supports_thinking(root, settings.extraction_model, timeout=2):
        return None
    return OllamaCapabilities(
        schema_format_supported=mode is OllamaRequestMode.SCHEMA,
        json_format_supported=mode is OllamaRequestMode.JSON,
        think_field_supported=True,
        num_predict_option_supported=True,
    )


def reads_elsewhere(asked: str | None) -> bool:
    """Whether a message would now be read by an AI that is not on this computer."""

    app = get_settings()
    if native_extraction_model(app) is not None:
        return False
    settings = with_chat_model(MemorySettings.from_settings(app))
    return online_reader(asked, settings) is not None or (
        coding_app_reader(asked, settings) is not None
    )


def who_was_asked(asked: str | None) -> str:
    """Which AI saw a message: the coding app, or the model its route leads to now."""

    if not asked or asked in EXTERNAL_EXECUTORS:
        return asked or ""
    from app.services.provider_runtime.router import select

    try:
        chosen = select("chat", asked)
        return f"{chosen['provider_id']}/{chosen['model_id']}"
    except Exception:  # noqa: BLE001 - no usable route: then nobody online reads it either
        return ""


def _build_extraction_model(
    settings: MemorySettings, asked: str | None = None
) -> ExtractionModelProvider:
    native = native_extraction_model(get_settings())
    if native is not None:
        return NativeExtractionProvider(
            native,
            connect_timeout_seconds=settings.extraction_connect_timeout_seconds,
            response_timeout_seconds=settings.extraction_response_timeout_seconds,
        )
    settings = with_chat_model(settings)
    online = online_reader(asked, settings)
    if online is not None:
        return online
    coding_app = coding_app_reader(asked, settings)
    if coding_app is not None:
        return coding_app
    request_mode, capabilities = _resolve_ollama_request_mode(settings)
    if capabilities is None and engine_traits(settings.extraction_provider).load_per_request:
        capabilities = _capabilities_before_negotiation(settings, request_mode)
    return build_extraction_model_provider(
        settings.extraction_provider,
        settings.extraction_endpoint,
        model=settings.extraction_model,
        connect_timeout_seconds=settings.extraction_connect_timeout_seconds,
        response_timeout_seconds=settings.extraction_response_timeout_seconds,
        ollama_request_mode=request_mode,
        ollama_capabilities=capabilities,
        two_stage=settings.two_stage_extraction_enabled,
    )


def build_memory_runtime(profile: dict, *, asked: str | None = None) -> MemoryRuntime:
    """``asked`` is the route whose model has seen the message: the only online model that may
    read it for memories, when no model on this computer can."""

    profile_id = str(profile["id"])
    guest = bool(profile.get("is_guest"))
    settings = MemorySettings.from_settings(get_settings())
    database_url = database_url_for(profile_id, guest=guest)
    owner_id = str(profile["owner_id"])
    database_identity = database_identity_for_profile(profile_id, guest=guest)
    _ensure_memory_schema(database_url, owner_id, database_identity)
    crypto = memory_crypto_for_profile(profile)
    coordinator = MemoryMutationCoordinator(
        flags=settings,
        payload_provider=crypto,
        fingerprint_provider=crypto,
        tombstone_provider=crypto,
        key_versions=crypto,
    )
    generic = GenericMemoryAdapter(coordinator)
    chat = ChatMemoryAdapter(coordinator)
    extraction = MemoryExtractionCoordinator(
        chat,
        # Negotiation can load another Ollama model. Start it only when
        # extraction needs a model, after its policy and deterministic checks.
        model_factory=(
            partial(_build_extraction_model, settings, asked)
            if settings.extraction_enabled and settings.live_extraction_model_enabled
            else None
        ),
        duplicate_finder=build_semantic_duplicate_finder(
            database_url=database_url,
            owner_id=owner_id,
            database_identity=database_identity,
            flags=settings,
            settings=get_settings(),
        ),
        duplicate_threshold=get_settings().memory_semantic_duplicate_threshold,
    )
    return MemoryRuntime(profile, settings, coordinator, generic, chat, extraction)
