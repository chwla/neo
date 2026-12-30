import sqlite3
from collections.abc import Generator
from threading import Lock

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import active_profile_database_url, get_settings
from app.db.base import Base


def build_engine(database_url: str | None = None):
    """Create a SQLAlchemy engine for SQLite-first local storage."""

    url = database_url or get_settings().database_url
    connect_args = {"check_same_thread": False, "timeout": 30} if url.startswith("sqlite") else {}
    created_engine = create_engine(url, connect_args=connect_args, future=True)
    if url.startswith("sqlite"):
        configure_sqlite(created_engine)
    return created_engine


def configure_sqlite(created_engine) -> None:
    """Tune SQLite for a local app with Streamlit/API readers and short writes."""

    @event.listens_for(created_engine, "connect")
    def set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA foreign_keys=ON")
        # What is deleted is overwritten. FAST would leave it in pages that become empty,
        # which is most of it when much is deleted at once; the cost is not noticeable.
        cursor.execute("PRAGMA secure_delete=ON")
        cursor.close()


engine = build_engine()
_sessionmakers: dict[str, sessionmaker] = {}
# Chat generation workers, memory extraction threads, and API requests all
# resolve session factories concurrently.  Without this lock two threads can
# each build an engine for the same URL; the loser is dropped without
# ``dispose()``, leaking its SQLite connection pool for the process lifetime.
_sessionmakers_lock = Lock()


def _sessionmaker_for_current_database() -> sessionmaker:
    url = active_profile_database_url.get() or get_settings().database_url
    cached = _sessionmakers.get(url)
    if cached is not None:
        return cached
    with _sessionmakers_lock:
        existing = _sessionmakers.get(url)
        if existing is not None:
            return existing
        bind = engine if url == str(engine.url) else build_engine(url)
        _sessionmakers[url] = sessionmaker(
            bind=bind, autoflush=False, autocommit=False, future=True
        )
    return _sessionmakers[url]


def release_database(database_url: str) -> None:
    """Close and forget the cached engine for a database about to be deleted.

    Engines are cached per URL for the life of the process. Without this, a deleted
    guest or account keeps its pooled connections, and the deleted files they hold
    open, until the process exits; on Windows the open files also stop the delete.
    """

    with _sessionmakers_lock:
        cached = _sessionmakers.pop(database_url, None)
    bind = cached.kw.get("bind") if cached is not None else None
    if bind is not None and bind is not engine:
        bind.dispose()


def checkpoint_databases() -> None:
    """Fold every open database's write-ahead log back into its file.

    Run at shutdown. Without it a clean stop left megabytes of ``-wal`` beside
    each database, and a copy of the ``.db`` file alone -- the obvious way to
    back Neo up -- silently missed whatever was still in the log.
    """

    with _sessionmakers_lock:
        binds = [maker.kw.get("bind") for maker in _sessionmakers.values()]
    for bind in {engine, *[item for item in binds if item is not None]}:
        if not str(bind.url).startswith("sqlite"):
            continue
        try:
            with bind.connect() as connection:
                connection.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:  # noqa: BLE001 - best effort; the log is replayed on next open
            continue


def empty_log(db: Session) -> None:
    """Fold the write-ahead log into the database, so that what a person just deleted isn't
    left in it. Call it after the commit.

    The log empties by itself only when the last connection closes, and while Neo runs one is
    nearly always open. Somebody reading right now is waited for, but not for long.
    """

    url = db.get_bind().engine.url
    if not str(url).startswith("sqlite") or not url.database or url.database == ":memory:":
        return
    try:
        conn = sqlite3.connect(url.database, timeout=2)
    except sqlite3.Error:
        return
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        pass  # It is folded in later; the deletion itself is done.
    finally:
        conn.close()


class _ProfileAwareSessionFactory:
    """Keep legacy ``SessionLocal()`` callers isolated to the active profile."""

    def __call__(self, *args, **kwargs):
        return _sessionmaker_for_current_database()(*args, **kwargs)


SessionLocal = _ProfileAwareSessionFactory()


def initialize_database(database_url: str | None = None) -> None:
    """Create the local schema when running without migrations."""

    import app.models  # noqa: F401

    target_engine = engine if database_url is None else build_engine(database_url)
    try:
        Base.metadata.create_all(bind=target_engine)
        ensure_chat_message_metadata_columns(target_engine)
        ensure_chat_generation_columns(target_engine)
        ensure_chat_columns(target_engine)
    finally:
        if target_engine is not engine:
            target_engine.dispose()


def ensure_chat_columns(target_engine=engine) -> None:
    """Add chat columns introduced after the initial schema.

    A database created before pinning existed has no `pinned` column, and the
    sidebar orders by it on every read, so the column is added with a default
    rather than left to fail the first query.  The agent columns arrived with
    the unified thread: an agent turn reads its workspace and permission mode
    from the chat, so a database missing them answers every send with an error.
    """

    inspector = inspect(target_engine)
    if "chats" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("chats")}
    columns = {
        "pinned": "BOOLEAN NOT NULL DEFAULT 0",
        "repo_id": "VARCHAR(64)",
        "agent_mode": "VARCHAR(16) NOT NULL DEFAULT 'normal'",
        "effort": "VARCHAR(16) NOT NULL DEFAULT 'low'",
        "agent_definition_id": "VARCHAR(64)",
        "disabled_tools": "JSON NOT NULL DEFAULT '[]'",
        "skill_overrides": "JSON NOT NULL DEFAULT '{}'",
        "executor": "VARCHAR(24) NOT NULL DEFAULT 'neo'",
        "external_models": "JSON NOT NULL DEFAULT '{}'",
        "external_efforts": "JSON NOT NULL DEFAULT '{}'",
    }
    with target_engine.begin() as connection:
        for name, column_type in columns.items():
            if name not in existing:
                connection.execute(text(f"ALTER TABLE chats ADD COLUMN {name} {column_type}"))
        # Two columns once had a default with quotes around it. A chat opened for a
        # task took it over, could not be read, and no chat in the profile opened again.
        for name, empty in (("disabled_tools", "[]"), ("skill_overrides", "{}")):
            connection.execute(
                text(f"UPDATE chats SET {name} = :empty WHERE {name} = :quoted"),
                {"empty": empty, "quoted": f"'{empty}'"},
            )


def ensure_chat_message_metadata_columns(target_engine=engine) -> None:
    """Add nullable chat metadata columns for existing SQLite databases."""

    inspector = inspect(target_engine)
    if "chat_messages" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("chat_messages")}
    columns = {
        "prompt_tokens": "INTEGER",
        "completion_tokens": "INTEGER",
        "total_tokens": "INTEGER",
        "duration_ms": "INTEGER",
        "thinking": "TEXT",
        "response_kind": "VARCHAR(40)",
        "provider_name": "VARCHAR(120)",
        "model_name": "VARCHAR(240)",
        "route_name": "VARCHAR(120)",
        "finish_reason": "VARCHAR(40)",
        "trace_id": "VARCHAR(80)",
        "metadata_json": "TEXT",
        "generation_id": "VARCHAR(36)",
    }
    with target_engine.begin() as connection:
        for name, column_type in columns.items():
            if name not in existing:
                connection.execute(
                    text(f"ALTER TABLE chat_messages ADD COLUMN {name} {column_type}")
                )
        connection.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_chat_messages_generation "
                "ON chat_messages (generation_id)"
            )
        )


def ensure_chat_generation_columns(target_engine=engine) -> None:
    """Add streaming fields introduced after the initial chat-generation schema."""

    inspector = inspect(target_engine)
    if "chat_generations" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("chat_generations")}
    columns = {
        "thinking": "TEXT",
        "status_detail": "VARCHAR(120)",
        "timezone": "VARCHAR(80)",
        "locale": "VARCHAR(40)",
        "response_kind": "VARCHAR(40)",
        "provider_name": "VARCHAR(120)",
        "model_name": "VARCHAR(240)",
        "route_name": "VARCHAR(120)",
        "finish_reason": "VARCHAR(40)",
        "trace_id": "VARCHAR(80)",
        "metadata_json": "TEXT",
        "prompt_tokens": "INTEGER",
        "completion_tokens": "INTEGER",
        "total_tokens": "INTEGER",
        "duration_ms": "INTEGER",
        "worker_id": "VARCHAR(36)",
        "heartbeat_at": "DATETIME",
        "lease_token": "VARCHAR(36)",
        "attempt_count": "INTEGER NOT NULL DEFAULT 0",
    }
    with target_engine.begin() as connection:
        for name, column_type in columns.items():
            if name not in existing:
                connection.execute(
                    text(f"ALTER TABLE chat_generations ADD COLUMN {name} {column_type}")
                )


initialize_database()


def get_db() -> Generator[Session, None, None]:
    """Yield a database session for request-scoped usage."""

    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
