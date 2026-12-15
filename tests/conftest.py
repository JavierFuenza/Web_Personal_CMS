"""Pruebas locales con CPython: D1 falso sobre sqlite3 y binding EMAIL falso.

    uv run --with fastapi --with jinja2 --with python-multipart --with httpx --with pytest pytest tests
"""

import base64
import hashlib
import json
import os
import sqlite3
import sys
import time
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


# --- Cloudflare Access de prueba ----------------------------------------------------
# Access firma un JWT (RS256) por peticion y lo manda en Cf-Access-Jwt-Assertion.
# Para probar la validacion (CMS-02 en docs/seguridad.md) las pruebas firman sus
# propios JWT con esta clave RSA, generada SOLO para las pruebas: no protege nada
# real. El fixture `access_de_prueba` hace que access.get_jwks(env) devuelva su
# clave publica en vez de pedirla a <equipo>.cloudflareaccess.com/cdn-cgi/access/certs.

ACCESS_TEAM_DOMAIN = "https://equipo-de-prueba.cloudflareaccess.com"
ACCESS_AUD = "aud-de-prueba-0123456789abcdef"
TEST_KID = "clave-de-prueba"
_TEST_E = 65537
_TEST_N = int(
    "d6cf607b97e24f0b8f04039d8f6ccce5f327bcf71d64d87947801add1efa114c"
    "79d20a580d2390afa4baa288d1d128094e56962bfd5d8c93f51601c07ce09be4"
    "cfa805681ee4835b6c8941d6e0b8b48fadbc49b2556363b4d866c1f12e767b1d"
    "5c031e1e7c85b3e86f80eded1aa9d3ac0ada5307ffe8c0a50940c2e790ca72d9"
    "4fd1b0c088635e30a716289c722e06b9d4c5de4f12905ab886b76c25816b94d4"
    "9e3cef3cd1e1711ecedb12182120a46a7b860f2994a3563ba247abc55f4b7faf"
    "2b050ae7ad9487a4efe0ae321153f550a7ee4d28751b2e9a1a0fb20acca9e42c"
    "1105412b4ddf4b3251df61910a108bd09691583155a85920a12aee3b2a07c429", 16)
_TEST_D = int(
    "ab334c2a34bae154ccfede02cd346179437a0058d2cc74daf3e95d7fae188f80"
    "ebf642d83a608607f6b9e8a032d90797a31fcf3ff00686ebc5016d140472decc"
    "55d40bbb1823f7acfdabc71582b4b2f36ffc08a060fd7d91bc86e93b5754867a"
    "b7c2a45697d7d7b3006b393527730288b37d9d7f5aae1e1b6a6c7aea23b3b623"
    "9670ec59ac8a4c1bcd2c48c5d9444c58236979ad4bb4e0b60f6cd0527c22093b"
    "f900c163b14966be258680e02abf01b3b9e09609b250ff4acc796898f88589ab"
    "7c0ff11f664f5fcf75f9d4dba9db4b8ada1261492d5a40f3f7ac0d305d213e1e"
    "7fecbc29a41ecf6820258a6ff9a5203c8e543cda00107b6b96f1524eca562c9", 16)
# DigestInfo de SHA-256 para el relleno PKCS#1 v1.5 (RFC 8017, 9.2).
_SHA256_DIGESTINFO = bytes.fromhex("3031300d060960864801650304020105000420")


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _int_bytes(i):
    return i.to_bytes((i.bit_length() + 7) // 8, "big")


TEST_JWK = {"kid": TEST_KID, "kty": "RSA", "alg": "RS256", "use": "sig",
            "e": b64url(_int_bytes(_TEST_E)), "n": b64url(_int_bytes(_TEST_N))}


def firmar_jwt(claims=None, header=None, kid=TEST_KID):
    """JWT RS256 como los de Access. `claims` y `header` pisan los valores por defecto."""
    ahora = int(time.time())
    payload = {"aud": [ACCESS_AUD], "iss": ACCESS_TEAM_DOMAIN, "email": "javier@example.com",
               "sub": "usuario-de-prueba", "type": "app", "iat": ahora, "nbf": ahora, "exp": ahora + 3600}
    payload.update(claims or {})
    cabecera = {"alg": "RS256", "kid": kid, "typ": "JWT"}
    cabecera.update(header or {})
    entrada = f"{b64url(json.dumps(cabecera).encode())}.{b64url(json.dumps(payload).encode())}"
    k = (_TEST_N.bit_length() + 7) // 8
    digest = _SHA256_DIGESTINFO + hashlib.sha256(entrada.encode()).digest()
    em = b"\x00\x01" + b"\xff" * (k - len(digest) - 3) + b"\x00" + digest
    firma = pow(int.from_bytes(em, "big"), _TEST_D, _TEST_N).to_bytes(k, "big")
    return f"{entrada}.{b64url(firma)}"


@pytest.fixture(autouse=True)
def access_de_prueba(monkeypatch):
    """access.get_jwks(env) devuelve la clave de prueba (no sale a internet)."""
    import access

    async def get_jwks(env):
        return [TEST_JWK]

    monkeypatch.setattr(access, "get_jwks", get_jwks, raising=False)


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
        self.ACCESS_TEAM_DOMAIN = ACCESS_TEAM_DOMAIN
        self.ACCESS_AUD = ACCESS_AUD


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

    # Las rutas /app/api exigen la cabecera que agrega Cloudflare Access: un JWT
    # valido firmado con la clave de prueba (ver firmar_jwt).
    return TestClient(app, headers={"Cf-Access-Jwt-Assertion": firmar_jwt(),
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
