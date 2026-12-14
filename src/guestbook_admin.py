"""Moderacion del libro de visitas (JSON, para la app del telefono).

Vive en el CMS para quedar detras de Cloudflare Access igual que el panel.
Las firmas las crea la API publica (Api-Web-Personal, POST /api/guestbook) en
estado 'pending'; aqui se aprueban, se responden o se borran.

Tabla: guestbook_entry (ver sql/guestbook_newsletter.sql en Api-Web-Personal).
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

import db
from access import require_access

router = APIRouter(prefix="/app/api/guestbook", dependencies=[Depends(require_access)])

MAX_REPLY = 1000
_COLUMNS = ("id, name, website, message, reply, status, flag, link_count, "
            "created_at, approved_at, replied_at")


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Moderate(BaseModel):
    status: str | None = None          # 'approved' | 'pending'
    reply: str | None = None           # "" o null borra la respuesta
    clear_reply: bool = False


async def _get(env, entry_id):
    row = await env.cms.prepare(
        f"SELECT {_COLUMNS} FROM guestbook_entry WHERE id = ?").bind(entry_id).first()
    return db._to_dict(row)


@router.get("")
async def list_entries(request: Request, status: str = "pending", limit: int = 50, offset: int = 0):
    env = request.scope["env"]
    if status not in ("pending", "approved"):
        raise HTTPException(400, "status debe ser 'pending' o 'approved'")
    limit = max(1, min(limit, 200))
    res = await env.cms.prepare(
        f"SELECT {_COLUMNS} FROM guestbook_entry WHERE status = ? ORDER BY id DESC LIMIT ? OFFSET ?"
    ).bind(status, limit, max(0, offset)).all()
    counts = db._to_list(await env.cms.prepare(
        "SELECT status, COUNT(*) AS n FROM guestbook_entry GROUP BY status").all())
    by_status = {r["status"]: r["n"] for r in counts}
    return {
        "items": db._to_list(res),
        "total": by_status.get(status, 0),
        "counts": {"pending": by_status.get("pending", 0), "approved": by_status.get("approved", 0)},
    }


@router.patch("/{entry_id}")
async def moderate(request: Request, entry_id: int, data: Moderate):
    """Aprobar, volver a 'por leer' y/o responder. 'aprobar y responder' es
    una sola llamada con status y reply."""
    env = request.scope["env"]
    entry = await _get(env, entry_id)
    if entry is None:
        raise HTTPException(404, "No existe")

    if data.status is not None:
        if data.status not in ("approved", "pending"):
            raise HTTPException(400, "status debe ser 'approved' o 'pending'")
        if data.status != entry["status"]:
            approved_at = _now() if data.status == "approved" else None
            await env.cms.prepare(
                "UPDATE guestbook_entry SET status = ?, approved_at = ? WHERE id = ?"
            ).bind(data.status, approved_at, entry_id).run()

    if data.clear_reply or (data.reply is not None and not data.reply.strip()):
        await env.cms.prepare(
            "UPDATE guestbook_entry SET reply = NULL, replied_at = NULL WHERE id = ?"
        ).bind(entry_id).run()
    elif data.reply is not None:
        reply = data.reply.strip().replace("\r\n", "\n")
        if len(reply) > MAX_REPLY:
            raise HTTPException(400, f"La respuesta puede tener hasta {MAX_REPLY} caracteres")
        await env.cms.prepare(
            "UPDATE guestbook_entry SET reply = ?, replied_at = ? WHERE id = ?"
        ).bind(reply, _now(), entry_id).run()

    return await _get(env, entry_id)


@router.delete("/{entry_id}")
async def delete(request: Request, entry_id: int):
    env = request.scope["env"]
    if await _get(env, entry_id) is None:
        raise HTTPException(404, "No existe")
    await env.cms.prepare("DELETE FROM guestbook_entry WHERE id = ?").bind(entry_id).run()
    return {"ok": True}
