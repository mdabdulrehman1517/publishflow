"""Throwaway PostgreSQL databases for tests. Never touches the development database."""

from __future__ import annotations

import os
import secrets

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

PREFIX = "flipos_test_"


def admin_url() -> str:
    return make_url(os.environ["DATABASE_URL"]).set(database="postgres").render_as_string(hide_password=False)


def url_for(dbname: str) -> str:
    return make_url(os.environ["DATABASE_URL"]).set(database=dbname).render_as_string(hide_password=False)


def create_database() -> str:
    name = PREFIX + secrets.token_hex(6)
    eng = create_engine(admin_url(), isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    eng.dispose()
    return name


def drop_database(name: str) -> None:
    assert name.startswith(PREFIX), "refusing to drop a non-test database"
    eng = create_engine(admin_url(), isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    eng.dispose()


def upgrade(url: str, revision: str = "head") -> None:
    from alembic import command
    from alembic.config import Config

    from flipos_instagram.settings import get_settings

    cfg = Config()
    cfg.set_main_option("script_location", str(get_settings().migrations_dir))
    cfg.cmd_opts = type("O", (), {"x": [f"url={url}"]})()  # picked up by migrations/env.py
    command.upgrade(cfg, revision)


def downgrade(url: str, revision: str = "base") -> None:
    from alembic import command
    from alembic.config import Config

    from flipos_instagram.settings import get_settings

    cfg = Config()
    cfg.set_main_option("script_location", str(get_settings().migrations_dir))
    cfg.cmd_opts = type("O", (), {"x": [f"url={url}"]})()
    command.downgrade(cfg, revision)
