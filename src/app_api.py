"""API JSON de la app movil para publicar (PWA servida en /app/).

Vive en el mismo Worker que el panel, asi que queda detras de la misma
aplicacion de Cloudflare Access: el navegador manda la cookie de Access y no
hace falta ningun token propio. Como defensa extra, cada ruta valida el JWT
`Cf-Access-Jwt-Assertion` que Access agrega a las peticiones autenticadas
(src/access.py), para que un despliegue sin Access no quede abierto por accidente
(en desarrollo local, en localhost, se puede saltar con APP_DEV = "1").

Rutas (todas bajo /app/api):
  GET    /me                      quien esta conectado (para comprobar sesion)
  GET    /feed?status=&limit=&offset=   entries + notas, por fecha
  GET    /albums
  POST   /photos                  crea un lote de fotos ya subidas a R2
  POST   /videos                  crea un video ya subido a R2
  GET    /entries/{id}            foto, video o escrito con todos sus campos
  PUT    /entries/{id}            edita cualquiera de ellos (lo mismo que /editar del panel)
  DELETE /entries/{id}            lo borra, con su archivo en R2
  POST   /entries/bulk            {action: publish|draft|delete, entries: [ids], notes: [ids]}
  POST   /posts                   escrito nuevo (borrador o publicado)
  GET    /posts/{id}
  PUT    /posts/{id}
  POST   /notes                   nota corta
  GET    /notes/{id}
  PUT    /notes/{id}
  DELETE /notes/{id}
  GET    /ahora
  PUT    /ahora
  GET    /pagina                  textos fijos del sitio (perfil, fijado, ...)
  PUT    /pagina/{bloque}

La subida de archivos reutiliza POST /upload-url (URL firmada para PUT directo
a R2), la misma que usa el formulario del panel.
"""

import re

from fastapi import APIRouter, Depends, HTTPException, Request

import app_db
import db
import uploads
from access import require_access

MAX_NOTE = 500
MAX_AHORA_LINES = 12
MAX_AHORA_LINE = 200


router = APIRouter(prefix="/app/api", dependencies=[Depends(require_access)])


# --- helpers ----------------------------------------------------------------

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_ACCENTS = str.maketrans("áéíóúüñÁÉÍÓÚÜÑ", "aeiouunAEIOUUN")


def slugify(text):
    text = (text or "").translate(_ACCENTS).strip().lower()
    return _SLUG_RE.sub("-", text).strip("-")


async def unique_slug(env, base, own_id=None):
    base = base or "entrada"
    slug, n = base, 2
    while await db.slug_exists(env, slug):
        if own_id is not None:
            row = await env.cms.prepare("SELECT id FROM entry WHERE slug = ?").bind(slug).first()
            if row is not None and db._to_dict(row)["id"] == own_id:
                return slug
        slug = f"{base}-{n}"
        n += 1
    return slug


async def chosen_slug(env, raw, own_id=None):
    """Slug escrito a mano. Si ya lo usa otra entrada, error en vez de cambiarlo."""
    slug = slugify(clean_str(raw, 120) or "")
    if not slug:
        return None
    row = db._to_dict(await env.cms.prepare("SELECT id FROM entry WHERE slug = ?").bind(slug).first())
    if row and row["id"] != own_id:
        raise HTTPException(status_code=400, detail=f"La dirección «{slug}» ya la usa otra entrada")
    return slug


def clean_str(value, max_len=None):
    if value is None:
        return None
    value = str(value).strip()
    if max_len:
        value = value[:max_len]
    return value or None


def clean_tags(value):
    if isinstance(value, str):
        value = value.split(",")
    out, seen = [], set()
    for t in value or []:
        t = str(t).strip().lower()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def key_de_r2(f):
    """La key de R2 del archivo `f` ({key, ...}), None si no trae; 400 si no tiene el formato
    que emite /upload-url (CMS-05). Se valida el valor tal cual llega: clean_str recorta
    espacios y saltos de linea y dejaria pasar `x.jpg\\n`."""
    raw = f.get("key") if isinstance(f, dict) else None
    if raw is None or raw == "":
        return None
    if not uploads.key_valida(raw):
        raise HTTPException(status_code=400, detail="Key de archivo invalida")
    return raw


def int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def media_url(env, key):
    base = getattr(env, "R2_PUBLIC_BASE", None)
    if not key or not base:
        return None
    return f"{base}/{key}"


async def body_json(request):
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="JSON invalido")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="JSON invalido")
    return data


async def notify(env, kind, ids, intro=None):
    """Avisa a los suscriptores via el modulo de newsletter, si esta desplegado.

    Devuelve True si se encolo el aviso, False si el modulo no existe todavia o
    fallo (la publicacion no se deshace por eso).
    """
    try:
        import newsletter
    except ImportError:
        return False
    try:
        await newsletter.notify_entry(env, kind, ids if len(ids) > 1 else ids[0], intro=intro)
        return True
    except Exception:
        return False


# --- sesion / listados -------------------------------------------------------

@router.get("/me")
async def me(request: Request, user: str = Depends(require_access)):
    env = request.scope["env"]
    return {"email": user, "media_base": getattr(env, "R2_PUBLIC_BASE", None)}


@router.get("/feed")
async def feed(request: Request, status: str = "published", limit: int = 20, offset: int = 0):
    if status not in ("draft", "published"):
        raise HTTPException(status_code=400, detail="status invalido")
    env = request.scope["env"]
    rows = await app_db.feed(env, status, max(1, min(limit, 100)), max(0, offset))
    return {"items": rows}


@router.get("/albums")
async def albums(request: Request):
    return {"items": await app_db.albums(request.scope["env"])}


# --- fotos ------------------------------------------------------------------

@router.post("/photos")
async def create_photos(request: Request):
    """Crea una entry por foto. Los archivos ya estan en R2 (PUT directo)."""
    env = request.scope["env"]
    data = await body_json(request)
    files = data.get("files") or []
    if not files or len(files) > 100:
        raise HTTPException(status_code=400, detail="Faltan fotos")

    film = clean_str(data.get("film_stock"), 120)
    shared = {
        "type":         "photo",
        "description":  clean_str(data.get("text"), 4000),
        "body":         None,
        "taken_at":     clean_str(data.get("taken_at"), 30),
        "is_analog":    1 if (data.get("is_analog") or film) else 0,
        "camera_model": clean_str(data.get("camera_model"), 120),
        "film_stock":   film,
        "album":        clean_str(data.get("album"), 120),
        "duration":     None,
    }
    tags = clean_tags(data.get("tags"))
    status = "draft" if data.get("status") == "draft" else "published"

    keys = [key_de_r2(f) for f in files]  # todo el lote se valida antes de crear algo
    if not all(keys):
        raise HTTPException(status_code=400, detail="Foto sin key")

    ids = []
    for f, key in zip(files, keys):
        title = clean_str(f.get("title"), 200)
        name = (f.get("name") or "").rsplit(".", 1)[0]
        slug = await unique_slug(env, slugify(title) or slugify(name) or "foto")
        own_desc = clean_str(f.get("description"), 4000)
        try:
            entry_id = await db.create_entry(env, {
                **shared,
                "description": own_desc or shared["description"],
                "title":     title,
                "slug":      slug,
                "tags":      clean_tags(tags + clean_tags(f.get("tags"))),
                "file_path": key,
                "file_size": int_or_none(f.get("size")),
                "width":     int_or_none(f.get("width")),
                "height":    int_or_none(f.get("height")),
            })
        except Exception:
            try:
                await uploads.borrar_si_huerfano(env, key)
            except Exception:
                pass
            raise HTTPException(status_code=500, detail=f"No se pudo guardar {title or name}")
        if status == "published":
            await app_db.set_entry_status(env, entry_id, "published")
        ids.append(entry_id)

    notified = False
    if status == "published" and data.get("notify"):
        notified = await notify(env, "photo", ids)
    return {"ids": ids, "status": status, "notified": notified}


# --- escritos ---------------------------------------------------------------

def _post_payload(data):
    title = clean_str(data.get("title"), 200)
    body = data.get("body") or ""
    if not title:
        raise HTTPException(status_code=400, detail="El escrito necesita titulo")
    status = "published" if data.get("status") == "published" else "draft"
    return title, body, clean_tags(data.get("tags")), status


@router.post("/posts")
async def create_post(request: Request):
    env = request.scope["env"]
    data = await body_json(request)
    title, body, tags, status = _post_payload(data)
    slug = await chosen_slug(env, data.get("slug")) or await unique_slug(env, slugify(title))
    entry_id = await db.create_entry(env, {
        "type": "post", "title": title, "description": None, "body": body,
        "slug": slug, "tags": tags, "file_path": None, "file_size": None,
        "width": None, "height": None, "taken_at": None, "is_analog": 0,
        "camera_model": None, "film_stock": None, "album": None, "duration": None,
    })
    if status == "published":
        await app_db.set_entry_status(env, entry_id, "published")
    notified = False
    if status == "published" and data.get("notify"):
        notified = await notify(env, "post", [entry_id])
    return {"id": entry_id, "slug": slug, "status": status, "notified": notified}


@router.get("/posts/{entry_id}")
async def get_post(request: Request, entry_id: int):
    env = request.scope["env"]
    post = await app_db.get_post(env, entry_id)
    if not post:
        raise HTTPException(status_code=404, detail="No existe")
    tags = await db.get_entry_tags(env, entry_id)
    post["tags"] = [t["tag_name"] for t in tags]
    return post


@router.put("/posts/{entry_id}")
async def update_post(request: Request, entry_id: int):
    env = request.scope["env"]
    data = await body_json(request)
    title, body, tags, status = _post_payload(data)
    entry, _ = await db.get_detail(env, entry_id)
    if not entry or entry["type"] != "post":
        raise HTTPException(status_code=404, detail="No existe")
    was_published = entry["status"] == "published"
    # Sin slug escrito a mano, solo cambia mientras es borrador: uno publicado
    # ya tiene enlaces.
    slug = await chosen_slug(env, data.get("slug"), own_id=entry_id)
    if not slug:
        slug = entry["slug"] if was_published and entry["slug"] else \
            await unique_slug(env, slugify(title), own_id=entry_id)
    await db.update_entry(env, entry_id, {
        **entry,
        "title": title, "body": body, "slug": slug, "tags": tags,
        "album": entry.get("album_name"),
    })
    await app_db.set_entry_status(env, entry_id, status)
    notified = False
    if status == "published" and not was_published and data.get("notify"):
        notified = await notify(env, "post", [entry_id])
    return {"id": entry_id, "slug": slug, "status": status, "notified": notified}


# --- videos -----------------------------------------------------------------

@router.post("/videos")
async def create_video(request: Request):
    """Crea la entry de un video ya subido a R2 (PUT directo)."""
    env = request.scope["env"]
    data = await body_json(request)
    f = data.get("file") or {}
    key = key_de_r2(f)
    if not key:
        raise HTTPException(status_code=400, detail="Falta el video")
    title = clean_str(data.get("title"), 200)
    name = (f.get("name") or "").rsplit(".", 1)[0]
    slug = await unique_slug(env, slugify(title) or slugify(name) or "video")
    status = "draft" if data.get("status") == "draft" else "published"
    try:
        entry_id = await db.create_entry(env, {
            "type": "video", "title": title, "slug": slug, "body": None,
            "description": clean_str(data.get("description"), 4000),
            "tags": clean_tags(data.get("tags")),
            "file_path": key, "file_size": int_or_none(f.get("size")),
            "width": int_or_none(f.get("width")), "height": int_or_none(f.get("height")),
            "duration": int_or_none(f.get("duration")),
            "taken_at": clean_str(data.get("taken_at"), 30), "is_analog": 0,
            "camera_model": clean_str(data.get("camera_model"), 120), "film_stock": None,
            "album": clean_str(data.get("album"), 120),
        })
    except Exception:
        try:
            await uploads.borrar_si_huerfano(env, key)
        except Exception:
            pass
        raise HTTPException(status_code=500, detail="No se pudo guardar el video")
    if status == "published":
        await app_db.set_entry_status(env, entry_id, "published")
    notified = False
    if status == "published" and data.get("notify"):
        notified = await notify(env, "video", [entry_id])
    return {"id": entry_id, "slug": slug, "status": status, "notified": notified}


# --- cualquier entry (fotos, videos, escritos) --------------------------------
# Lo mismo que /editar/{id} y /entries/bulk del panel, en JSON para la app.

async def _entry(env, entry_id):
    entry, tags = await db.get_detail(env, entry_id)
    if not entry:
        raise HTTPException(status_code=404, detail="No existe")
    return entry, [t["tag_name"] for t in tags]


@router.get("/entries/{entry_id}")
async def get_entry(request: Request, entry_id: int):
    env = request.scope["env"]
    entry, tags = await _entry(env, entry_id)
    return {**entry, "tags": tags, "url": media_url(env, entry.get("file_path"))}


@router.put("/entries/{entry_id}")
async def update_entry(request: Request, entry_id: int):
    env = request.scope["env"]
    entry, _ = await _entry(env, entry_id)
    data = await body_json(request)
    title = clean_str(data.get("title"), 200)
    if entry["type"] == "post" and not title:
        raise HTTPException(status_code=400, detail="El escrito necesita titulo")
    slug = await chosen_slug(env, data.get("slug"), own_id=entry_id) or entry["slug"] \
        or await unique_slug(env, slugify(title) or entry["type"], own_id=entry_id)
    film = clean_str(data.get("film_stock"), 120)
    await db.update_entry(env, entry_id, {
        **entry,
        "title": title,
        "description": clean_str(data.get("description"), 4000),
        "body": (data.get("body") or "") if entry["type"] == "post" else entry["body"],
        "slug": slug,
        "taken_at": clean_str(data.get("taken_at"), 30),
        "is_analog": 1 if (data.get("is_analog") or film) else 0,
        "camera_model": clean_str(data.get("camera_model"), 120),
        "film_stock": film,
        "album": clean_str(data.get("album"), 120),
        "tags": clean_tags(data.get("tags")),
    })
    status = data.get("status")
    notified = False
    if status in ("draft", "published"):
        await app_db.set_entry_status(env, entry_id, status)
        if status == "published" and entry["status"] != "published" and data.get("notify"):
            notified = await notify(env, entry["type"], [entry_id])
    entry, tags = await _entry(env, entry_id)
    return {**entry, "tags": tags, "url": media_url(env, entry.get("file_path")), "notified": notified}


async def _delete_entries(env, ids):
    keys = []
    for entry_id in ids:
        entry, _ = await db.get_detail(env, entry_id)
        if entry and entry.get("file_path"):
            keys.append(entry["file_path"])
    await db.delete_bulk(env, ids)
    for key in dict.fromkeys(keys):
        try:
            await uploads.borrar_si_huerfano(env, key)
        except Exception:
            pass  # no bloquear el borrado si R2 falla


@router.delete("/entries/{entry_id}")
async def delete_entry(request: Request, entry_id: int):
    env = request.scope["env"]
    await _entry(env, entry_id)
    await _delete_entries(env, [entry_id])
    return {"ok": True}


@router.post("/entries/bulk")
async def entries_bulk(request: Request):
    env = request.scope["env"]
    data = await body_json(request)
    action = data.get("action")
    entries = [i for i in (int_or_none(x) for x in (data.get("entries") or [])) if i]
    notes = [i for i in (int_or_none(x) for x in (data.get("notes") or [])) if i]
    if action not in ("publish", "draft", "delete") or not (entries or notes):
        raise HTTPException(status_code=400, detail="Acción o selección no válida")
    if action == "delete":
        await _delete_entries(env, entries)
        for note_id in notes:
            note = await app_db.get_note(env, note_id)
            await app_db.delete_note(env, note_id)
            if note and note.get("file_path"):
                try:
                    await uploads.borrar_si_huerfano(env, note["file_path"])
                except Exception:
                    pass
    else:
        status = "published" if action == "publish" else "draft"
        for entry_id in entries:
            await app_db.set_entry_status(env, entry_id, status)
        for note_id in notes:
            await app_db.set_note_status(env, note_id, status)
    return {"ok": True, "count": len(entries) + len(notes)}


# --- notas ------------------------------------------------------------------

def _note_payload(data):
    body = clean_str(data.get("body"))
    if not body:
        raise HTTPException(status_code=400, detail="La nota esta vacia")
    if len(body) > MAX_NOTE:
        raise HTTPException(status_code=400, detail=f"Maximo {MAX_NOTE} caracteres")
    f = data.get("file") or {}
    status = "draft" if data.get("status") == "draft" else "published"
    return (body, key_de_r2(f), int_or_none(f.get("width")),
            int_or_none(f.get("height")), status)


@router.post("/notes")
async def create_note(request: Request):
    env = request.scope["env"]
    data = await body_json(request)
    body, key, w, h, status = _note_payload(data)
    note_id = await app_db.create_note(env, body, key, w, h, status)
    notified = False
    if status == "published" and data.get("notify"):
        notified = await notify(env, "note", [note_id])
    return {"id": note_id, "status": status, "notified": notified}


@router.get("/notes/{note_id}")
async def get_note(request: Request, note_id: int):
    env = request.scope["env"]
    note = await app_db.get_note(env, note_id)
    if not note:
        raise HTTPException(status_code=404, detail="No existe")
    note["url"] = media_url(env, note.get("file_path"))
    return note


@router.put("/notes/{note_id}")
async def update_note(request: Request, note_id: int):
    env = request.scope["env"]
    data = await body_json(request)
    current = await app_db.get_note(env, note_id)
    if not current:
        raise HTTPException(status_code=404, detail="No existe")
    body, key, w, h, status = _note_payload(data)
    await app_db.update_note(env, note_id, body, key, w, h, status)
    if current.get("file_path") and current["file_path"] != key:
        try:
            await uploads.borrar_si_huerfano(env, current["file_path"])
        except Exception:
            pass
    return {"id": note_id, "status": status}


@router.delete("/notes/{note_id}")
async def delete_note(request: Request, note_id: int):
    env = request.scope["env"]
    current = await app_db.get_note(env, note_id)
    if not current:
        raise HTTPException(status_code=404, detail="No existe")
    await app_db.delete_note(env, note_id)
    if current.get("file_path"):
        try:
            await uploads.borrar_si_huerfano(env, current["file_path"])
        except Exception:
            pass
    return {"ok": True}


# --- ahora ------------------------------------------------------------------

@router.get("/ahora")
async def get_ahora(request: Request):
    return await app_db.get_ahora(request.scope["env"])


@router.put("/ahora")
async def put_ahora(request: Request):
    data = await body_json(request)
    lines = [clean_str(l, MAX_AHORA_LINE) for l in (data.get("lines") or [])]
    lines = [l for l in lines if l][:MAX_AHORA_LINES]
    if not lines:
        raise HTTPException(status_code=400, detail="Escribe al menos una linea")
    return await app_db.set_ahora(request.scope["env"], lines)


# --- textos del sitio -----------------------------------------------------------
#
# Bloques de texto que antes estaban escritos a mano en el HTML del sitio. Cada
# campo es (tipo, largo maximo); "links" es una lista de {texto, url} y
# "secciones" una lista de {titulo, texto}. Lo que falte o venga vacio queda
# vacio, y el sitio muestra entonces su texto original.

SITE_BLOCKS = {
    "perfil": {"nombre": ("str", 120), "alias": ("str", 160), "descripcion": ("str", 1000)},
    "fijado": {"visible": ("bool", None), "titulo": ("str", 200), "texto": ("str", 4000)},
    "me_gusta": {"texto": ("str", 1000)},
    "sitios": {"items": ("links", 30)},
    "otras_paginas": {"items": ("links", 30)},
    "ahora": {"bajada": ("str", 500), "secciones": ("secciones", 12)},
}

MAX_LINK_TEXT = 120
MAX_URL = 500
MAX_SECTION_TITLE = 60
MAX_SECTION_TEXT = 2000


def _clean_links(value, max_items):
    out = []
    for item in (value if isinstance(value, list) else [])[:max_items]:
        if not isinstance(item, dict):
            continue
        url = clean_str(item.get("url"), MAX_URL)
        texto = clean_str(item.get("texto"), MAX_LINK_TEXT)
        if not url and not texto:
            continue
        if not url or not re.match(r"^https?://[^\s]+$", url, re.I):
            raise HTTPException(status_code=400, detail=f"Enlace no valido: {url or texto}. Debe empezar con https://")
        out.append({"texto": texto or url, "url": url})
    return out


def _clean_secciones(value, max_items):
    out = []
    for item in (value if isinstance(value, list) else [])[:max_items]:
        if not isinstance(item, dict):
            continue
        titulo = clean_str(item.get("titulo"), MAX_SECTION_TITLE)
        texto = clean_str(item.get("texto"), MAX_SECTION_TEXT)
        if not titulo and not texto:
            continue
        if not titulo or not texto:
            raise HTTPException(status_code=400, detail="Cada seccion de /ahora necesita titulo y texto")
        out.append({"titulo": titulo, "texto": texto})
    return out


def clean_block(key, data):
    spec = SITE_BLOCKS.get(key)
    if spec is None:
        raise HTTPException(status_code=404, detail="Bloque desconocido")
    out = {}
    for field, (kind, size) in spec.items():
        value = data.get(field)
        if kind == "bool":
            out[field] = bool(value)
        elif kind == "links":
            out[field] = _clean_links(value, size)
        elif kind == "secciones":
            out[field] = _clean_secciones(value, size)
        else:
            out[field] = clean_str(value, size)
    return out


@router.get("/pagina")
async def get_pagina(request: Request):
    return await app_db.get_site_text(request.scope["env"])


@router.put("/pagina/{key}")
async def put_pagina(key: str, request: Request):
    value = clean_block(key, await body_json(request))
    return await app_db.set_site_text(request.scope["env"], key, value)
