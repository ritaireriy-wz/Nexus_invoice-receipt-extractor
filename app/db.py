"""Database connection."""

from functools import lru_cache

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.models import Base


@lru_cache
def get_engine():
    settings = get_settings()
    sqlite = settings.db_url.startswith("sqlite")
    if sqlite:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
    # Pooled connections, such as Neon's, can't keep prepared statements.
    options = {"check_same_thread": False, "timeout": 30} if sqlite else {"prepare_threshold": None}
    engine = create_engine(
        settings.db_url,
        connect_args=options,
        pool_pre_ping=not sqlite,
    )
    if sqlite:

        @event.listens_for(engine, "connect")
        def _configure(connection, _record):
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA foreign_keys=ON")

    with engine.begin() as connection:
        if not sqlite:
            # Several copies may start at once, and only one should create the tables.
            connection.execute(text("SELECT pg_advisory_xact_lock(20261228)"))
        Base.metadata.create_all(connection)
    return engine


def new_session() -> Session:
    return sessionmaker(get_engine(), expire_on_commit=False)()


def session_dependency():
    with new_session() as session:
        yield session
