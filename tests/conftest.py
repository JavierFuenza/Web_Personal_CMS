"""Pruebas locales con CPython: D1 falso sobre sqlite3 y binding EMAIL falso.

    uv run --with fastapi --with jinja2 --with python-multipart --with httpx --with pytest pytest tests
"""

import os
import sqlite3
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

# Modulos que solo existen en el runtime de Workers.
workers = types.ModuleType("workers")
workers.WorkerEntrypoint = object
sys.modules.setdefault("workers", workers)
sys.modules.setdefault("asgi", types.ModuleType("asgi"))

CMS_SCHEMA = """
CREATE TABLE album (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE);
CREATE TABLE entry (
    id INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT NOT NULL, title TEXT,
    description TEXT, body TEXT, slug TEXT UNIQUE, file_path TEXT, file_size INTEGER,
    width INTEGER, height INTEGER, taken_at TEXT, is_analog INTEGER DEFAULT 0,
    camera_model TEXT, film_stock TEXT, duration INTEGER, album_id INTEGER,
    status TEXT NOT NULL DEFAULT 'draft', created_at TEXT, published_at TEXT);
CREATE TABLE note (id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT, file_path TEXT,
    width INTEGER, height INTEGER, status TEXT, created_at TEXT, published_at TEXT);
CREATE TABLE tag (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE);
CREATE TABLE entry_tag (entry_id INTEGER NOT NULL, tag_id INTEGER NOT NULL,
    PRIMARY KEY (entry_id, tag_id));
CREATE TABLE ahora_snapshot (id INTEGER PRIMARY KEY AUTOINCREMENT, lines TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')));
"""


class _Meta:
    def __init__(self, cur):
        self.last_row_id = cur.lastrowid
        self.changes = cur.rowcount


class _Result:
    def __init__(self, rows, cur=None):
        self.results = rows
        self.meta = _Meta(cur) if cur is not None else None


class _Stmt:
    def __init__(self, conn, sql, params=()):
        self.conn, self.sql, self.params = conn, sql, params

    def bind(self, *params):
        return _Stmt(self.conn, self.sql, params)

    async def all(self):
        cur = self.conn.execute(self.sql, self.params)
        return _Result([dict(r) for r in cur.fetchall()], cur)

    async def first(self):
        row = self.conn.execute(self.sql, self.params).fetchone()
        return dict(row) if row else None

    async def run(self):
        cur = self.conn.execute(self.sql, self.params)
        self.conn.commit()
        return _Result([], cur)


class FakeD1:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(CMS_SCHEMA)
        self.conn.executescript((ROOT / "tests" / "guestbook_newsletter.sql").read_text())

    def prepare(self, sql):
        return _Stmt(self.conn, sql)


class FakeEmail:
    """Bandeja falsa: reemplaza el POST a la API REST de Email Sending (mailer._post)."""

    def __init__(self):
        self.sent = []
        self.fail_with = None

    async def post(self, msg):
        if self.fail_with:
            status = 429 if "LIMIT" in self.fail_with else 400
            return status, {"success": False, "result": None,
                            "errors": [{"code": 10000, "message": f"{self.fail_with}: fallo simulado"}]}
        self.sent.append(msg)
        return 200, {"success": True, "errors": [],
                     "result": {"delivered": [], "queued": [msg["to"]], "permanent_bounces": []}}


class FakeEnv:
    def __init__(self):
        self.cms = FakeD1()
        self.EMAIL = FakeEmail()
        self.CF_ACCOUNT_ID = "cuenta"
        self.EMAIL_API_TOKEN = "token"
        self.R2_PUBLIC_BASE = "https://media.example"
        self.SITE_BASE = "https://javierfuenzam.com"
        self.API_BASE = "https://api.javierfuenzam.com"
        self.NEWSLETTER_FROM = "newsletter@javierfuenzam.com"
        self.NEWSLETTER_FROM_NAME = "Javier Fuenzalida"
        self.NEWSLETTER_BATCH = "2"


@pytest.fixture(autouse=True)
def fake_mail_api(monkeypatch):
    """El mailer no sale a internet: entrega a env.EMAIL."""
    import mailer

    async def fake_post(env, msg):
        return await env.EMAIL.post(msg)

    monkeypatch.setattr(mailer, "_post", fake_post)


@pytest.fixture
def env():
    return FakeEnv()


@pytest.fixture
def client(env):
    from fastapi.testclient import TestClient
    import main

    async def app(scope, receive, send):
        scope["env"] = env
        await main.app(scope, receive, send)

    # Las rutas /app/api exigen la cabecera que agrega Cloudflare Access.
    return TestClient(app, headers={"Cf-Access-Jwt-Assertion": "test",
                                    "Cf-Access-Authenticated-User-Email": "javier@example.com"})


@pytest.fixture
def anon(env):
    """Cliente sin la cabecera de Access."""
    from fastapi.testclient import TestClient
    import main

    async def app(scope, receive, send):
        scope["env"] = env
        await main.app(scope, receive, send)

    return TestClient(app)
