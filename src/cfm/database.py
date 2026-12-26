"""Engine construction and per-request session handling."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from fastapi import Request
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .scopes import ADMISSIONS


class Base(DeclarativeBase):
    pass


def _fire_delete_triggers_on_replace(dbapi_connection: Any, _connection_record: Any) -> None:
    """Let the append-only triggers see the rows that ``INSERT OR REPLACE`` deletes.

    SQLite fires delete triggers for those rows only while
    ``recursive_triggers`` is on, which each connection sets for itself.
    """
    dbapi_connection.execute("PRAGMA recursive_triggers = ON")


def build_engine(database_url: str) -> Engine:
    connect_args: dict[str, object] = {}
    if database_url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
    engine = create_engine(
        database_url,
        connect_args=connect_args,
        pool_pre_ping=True,
    )
    if engine.dialect.name == "sqlite":
        event.listen(engine, "connect", _fire_delete_triggers_on_replace)
    return engine


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, class_=Session)


def get_session(request: Request) -> Generator[Session, None, None]:
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    with session_factory() as session:
        # From here on an audit entry needs a check that admitted its site.
        session.info[ADMISSIONS] = {}
        yield session
