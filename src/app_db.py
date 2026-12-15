"""Datos propios de la app movil (PWA en /app/).

Tablas nuevas, sin tocar `entry`:
  - note: notas cortas ("— nota"), con foto opcional.
  - ahora_snapshot: cada vez que se actualiza /ahora se guarda una fila con las
    lineas en JSON. La vigente es la ultima; las anteriores quedan de historial.
  - site_text: textos fijos del sitio que se editan desde la app (perfil,
    fijado, me gusta, enlaces, pagina /ahora). Una fila por bloque, JSON.

Se crean con CREATE TABLE IF NOT EXISTS desde `init_db` (POST /init), igual que
el esquema principal de db.py.
"""

import json

from db import _to_dict, _to_list

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS note (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    body         TEXT NOT NULL,
    file_path    TEXT,
    width        INTEGER,
    height       INTEGER,
    status       TEXT NOT NULL DEFAULT 'published' CHECK(status IN ('draft', 'published')),
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    published_at TEXT
);

CREATE TABLE IF NOT EXISTS ahora_snapshot (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    lines      TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);

CREATE TABLE IF NOT EXISTS site_text (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
)
"""

SITE_TEXT_TABLE_SQL = SCHEMA_SQL.split(";")[-1].strip()

NOW = "strftime('%Y-%m-%dT%H:%M:%S', 'now')"

# Feed de la pantalla de inicio: entries + notas en una sola lista por fecha.
FEED_SQL = f"""
SELECT * FROM (
    SELECT e.id, e.type AS kind, e.title, e.status, e.slug,
           COALESCE(e.published_at, e.created_at) AS date,
           a.name AS album_name
    FROM entry e LEFT JOIN album a ON a.id = e.album_id
    WHERE e.status = ?
    UNION ALL
    SELECT n.id, 'note' AS kind, n.body AS title, n.status, NULL AS slug,
           COALESCE(n.published_at, n.created_at) AS date, NULL AS album_name
    FROM note n
    WHERE n.status = ?
)
ORDER BY date DESC
LIMIT ? OFFSET ?
"""

ALBUMS_SQL = """
SELECT a.id, a.name, COUNT(e.id) AS count
FROM album a LEFT JOIN entry e ON e.album_id = a.id
GROUP BY a.id ORDER BY a.name
"""

PUBLISH_ENTRY_SQL = f"""
UPDATE entry SET status = 'published', published_at = COALESCE(published_at, {NOW})
WHERE id = ?
"""

DRAFT_ENTRY_SQL = "UPDATE entry SET status = 'draft' WHERE id = ?"

POST_SQL = """
SELECT e.id, e.title, e.body, e.slug, e.status, e.created_at, e.published_at
FROM entry e WHERE e.id = ? AND e.type = 'post'
"""

UPDATE_POST_SQL = "UPDATE entry SET title = ?, body = ?, slug = ? WHERE id = ? AND type = 'post'"

NOTE_SQL = "SELECT * FROM note WHERE id = ?"
CREATE_NOTE_SQL = f"""
INSERT INTO note (body, file_path, width, height, status, published_at)
VALUES (?, ?, ?, ?, ?, CASE WHEN ? = 'published' THEN {NOW} END)
"""
UPDATE_NOTE_SQL = f"""
UPDATE note SET body = ?, file_path = ?, width = ?, height = ?, status = ?,
    published_at = CASE WHEN ? = 'published' THEN COALESCE(published_at, {NOW}) END
WHERE id = ?
"""
DELETE_NOTE_SQL = "DELETE FROM note WHERE id = ?"
NOTE_STATUS_SQL = f"""
UPDATE note SET status = ?,
    published_at = CASE WHEN ? = 'published' THEN COALESCE(published_at, {NOW}) END
WHERE id = ?
"""

AHORA_SQL = "SELECT lines, created_at FROM ahora_snapshot ORDER BY id DESC LIMIT 1"
CREATE_AHORA_SQL = "INSERT INTO ahora_snapshot (lines) VALUES (?)"

SITE_TEXT_SQL = "SELECT key, value, updated_at FROM site_text"
SAVE_SITE_TEXT_SQL = f"""
INSERT INTO site_text (key, value, updated_at) VALUES (?, ?, {NOW})
ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
"""


async def init_db(env):
    statements = [s.strip() for s in SCHEMA_SQL.split(";") if s.strip()]
    await env.cms.batch([env.cms.prepare(s) for s in statements])


# --- feed / albums ----------------------------------------------------------

async def feed(env, status, limit=20, offset=0):
    res = await env.cms.prepare(FEED_SQL).bind(status, status, limit, offset).all()
    return _to_list(res)


async def albums(env):
    return _to_list(await env.cms.prepare(ALBUMS_SQL).all())


# --- entries (fotos y escritos) ----------------------------------------------

async def set_entry_status(env, entry_id, status):
    sql = PUBLISH_ENTRY_SQL if status == "published" else DRAFT_ENTRY_SQL
    await env.cms.prepare(sql).bind(entry_id).run()


async def get_post(env, entry_id):
    return _to_dict(await env.cms.prepare(POST_SQL).bind(entry_id).first())


async def update_post(env, entry_id, title, body, slug):
    await env.cms.prepare(UPDATE_POST_SQL).bind(title, body, slug, entry_id).run()


# --- notas ------------------------------------------------------------------

async def get_note(env, note_id):
    return _to_dict(await env.cms.prepare(NOTE_SQL).bind(note_id).first())


async def create_note(env, body, file_path, width, height, status):
    res = await env.cms.prepare(CREATE_NOTE_SQL).bind(
        body, file_path, width, height, status, status).run()
    return res.meta.last_row_id


async def update_note(env, note_id, body, file_path, width, height, status):
    await env.cms.prepare(UPDATE_NOTE_SQL).bind(
        body, file_path, width, height, status, status, note_id).run()


async def delete_note(env, note_id):
    await env.cms.prepare(DELETE_NOTE_SQL).bind(note_id).run()


async def set_note_status(env, note_id, status):
    await env.cms.prepare(NOTE_STATUS_SQL).bind(status, status, note_id).run()


# --- ahora ------------------------------------------------------------------

async def get_ahora(env):
    row = _to_dict(await env.cms.prepare(AHORA_SQL).first())
    if not row:
        return {"lines": [], "updated_at": None}
    return {"lines": json.loads(row["lines"]), "updated_at": row["created_at"]}


async def set_ahora(env, lines):
    await env.cms.prepare(CREATE_AHORA_SQL).bind(json.dumps(lines, ensure_ascii=False)).run()
    return await get_ahora(env)


# --- textos del sitio ---------------------------------------------------------

async def get_site_text(env):
    """{bloque: {...valor, updated_at}}. Vacio si la tabla no existe todavia."""
    try:
        rows = _to_list(await env.cms.prepare(SITE_TEXT_SQL).all())
    except Exception:
        return {}
    out = {}
    for r in rows:
        try:
            value = json.loads(r["value"])
        except ValueError:
            continue
        if isinstance(value, dict):
            out[r["key"]] = {**value, "updated_at": r["updated_at"]}
    return out


async def set_site_text(env, key, value):
    # La tabla se crea aqui tambien, para no depender de volver a abrir /init.
    await env.cms.prepare(SITE_TEXT_TABLE_SQL).run()
    await env.cms.prepare(SAVE_SITE_TEXT_SQL).bind(key, json.dumps(value, ensure_ascii=False)).run()
    return (await get_site_text(env)).get(key)
