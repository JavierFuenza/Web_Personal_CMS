"""Newsletter: armar el correo de una publicacion y mandarlo a los suscriptores.

Uso desde otros modulos (p.ej. la app al publicar con "avisar a los suscriptores"):

    import newsletter
    await newsletter.notify_entry(env, "post", 12)
    await newsletter.notify_entry(env, "photo", [40, 41, 42])   # lote = un solo aviso
    await newsletter.notify_entry(env, "note", 3, intro="Texto opcional arriba")

Crea una campana, encola una entrega por suscriptor activo y manda el primer
lote. El cron (Default.scheduled en main.py) manda el resto. Cada correo es
individual (su propio enlace de baja y List-Unsubscribe one-click).

Correo via la API REST de Cloudflare Email Sending (ver mailer.py). Diseno:
"NewsletterCorreo" del canvas del rediseno, pasado a tablas e estilos en linea
para que se vea bien en clientes de correo.

Tablas: subscriber, newsletter_campaign, newsletter_delivery
(sql/guestbook_newsletter.sql en Api-Web-Personal).
"""

import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

import db
import mailer
from access import require_access

router = APIRouter(prefix="/app/api/newsletter", dependencies=[Depends(require_access)])

UNSUB_PLACEHOLDER = "{{UNSUBSCRIBE_URL}}"
DEFAULT_BATCH = 45            # correos por invocacion (limite de subrequests)
STALE_CLAIM_MIN = 15          # entregas 'sending' colgadas vuelven a 'pending'
_STOP_CODES = {"E_RATE_LIMIT_EXCEEDED", "E_DAILY_LIMIT_EXCEEDED", "E_EMAIL_SENDING_NOT_READY",
               "E_INTERNAL_SERVER_ERROR", "E_ACCOUNT_SUSPENDED", "E_SENDER_DOMAIN_NOT_AVAILABLE",
               "E_SENDER_DOMAIN_NOT_CONFIGURED", "E_SENDER_NOT_VERIFIED"}
_MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
ACCENT = "#E00000"
MONO = "ui-monospace,'Courier New',monospace"
SERIF = "Georgia,'Times New Roman',serif"


# --- utilidades -------------------------------------------------------------------

def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ago(**delta):
    return (datetime.now(timezone.utc) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _env(env, name, default=""):
    value = getattr(env, name, None)
    return str(value) if value not in (None, "") else default


def esc(s):
    return (str(s if s is not None else "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;"))


def fmt_date(iso):
    """'2026-07-03T...' -> '03 jul 2026'."""
    try:
        d = datetime.strptime((iso or "")[:10], "%Y-%m-%d")
    except ValueError:
        return ""
    return f"{d.day:02d} {_MONTHS[d.month - 1]} {d.year}"


def plain(markdown, length=None):
    """Texto plano desde markdown (misma idea que _excerpt en la API)."""
    text = markdown or ""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(?m)^[ \t]*(?:#{1,6}|>|[-*+]|\d+\.)[ \t]+", "", text)
    text = re.sub(r"[*_~`]+|==", "", text)
    text = " ".join(text.split())
    if length and len(text) > length:
        text = text[:length].rsplit(" ", 1)[0].rstrip(",.;:") + "…"
    return text


def read_minutes(body):
    words = len(plain(body).split())
    return max(1, round(words / 200))


def _url(env, var, default, **values):
    template = _env(env, var, default)
    for k, v in values.items():
        template = template.replace("{" + k + "}", str(v if v is not None else ""))
    return template


def site_base(env):
    return _env(env, "SITE_BASE", "https://javierfuenzam.com").rstrip("/")


def api_base(env):
    return _env(env, "API_BASE", "https://api.javierfuenzam.com").rstrip("/")


def media_url(env, file_path):
    if not file_path:
        return None
    return f"{_env(env, 'R2_PUBLIC_BASE', 'https://media.javierfuenzam.com').rstrip('/')}/{file_path}"


def entry_url(env, kind, item):
    """URL publica de una publicacion. Las plantillas son variables de entorno
    para que sigan al rediseno sin tocar codigo."""
    if kind == "post":
        return _url(env, "POST_URL", site_base(env) + "/escrito.html?slug={slug}", slug=item.get("slug"), id=item["id"])
    if kind in ("photo", "video"):
        return _url(env, "PHOTO_URL", site_base(env) + "/foto.html?slug={slug}",
                    slug=item.get("slug"), id=item["id"])
    if kind == "album":
        return _url(env, "ALBUM_URL", site_base(env) + "/album.html?album={album_id}",
                    album_id=item.get("album_id") or "all")
    if kind == "note":
        return _url(env, "NOTE_URL", site_base(env) + "/#nota-{id}", id=item["id"])
    return site_base(env)


def unsubscribe_url(env, token):
    return f"{api_base(env)}/api/newsletter/unsubscribe?token={token}"


# --- lectura de contenido --------------------------------------------------------

_ENTRY_SQL = """
SELECT e.id, e.type, e.title, e.description, e.body, e.slug, e.file_path, e.width, e.height,
       e.taken_at, e.album_id, e.status, e.created_at, e.published_at, a.name AS album_name
FROM entry e LEFT JOIN album a ON a.id = e.album_id
WHERE e.id = ?
"""


async def _load_entry(env, entry_id):
    return db._to_dict(await env.cms.prepare(_ENTRY_SQL).bind(entry_id).first())


async def _load_note(env, note_id):
    try:
        return db._to_dict(await env.cms.prepare(
            "SELECT id, body, file_path, width, height, status, created_at, published_at "
            "FROM note WHERE id = ?").bind(note_id).first())
    except Exception:
        return None  # la tabla note aun no existe


def _ids(ids):
    if isinstance(ids, (list, tuple)):
        out = [int(i) for i in ids]
    else:
        out = [int(ids)]
    if not out:
        raise ValueError("Faltan ids")
    return out


async def load_content(env, kind, ids):
    """Devuelve (kind, items) validados. kind: post|photo|video|note."""
    ids = _ids(ids)
    if kind not in ("post", "photo", "video", "note"):
        raise ValueError("kind debe ser post, photo, video o note")
    if kind != "photo" and len(ids) > 1:
        raise ValueError("Solo las fotos se avisan en lote")
    items = []
    for i in ids:
        item = await (_load_note(env, i) if kind == "note" else _load_entry(env, i))
        if item is None:
            raise LookupError(f"No existe {kind} {i}")
        if kind != "note" and item["type"] != kind:
            raise ValueError(f"La entrada {i} es {item['type']}, no {kind}")
        if item.get("status") != "published":
            raise ValueError(f"{kind} {i} no está publicado: el correo enlazaría a una página que no existe")
        items.append(item)
    return kind, items


async def _since_last(env, exclude_kind, exclude_ids):
    """Lo publicado desde el ultimo newsletter, para 'TAMBIEN SUBI...'."""
    last = db._to_dict(await env.cms.prepare(
        "SELECT MAX(created_at) AS at FROM newsletter_campaign").first())
    since = (last or {}).get("at") or _ago(days=30)
    since_cmp = since.replace("Z", "")
    rows = db._to_list(await env.cms.prepare(
        "SELECT e.id, e.type, e.title, e.slug, e.album_id, a.name AS album_name, e.published_at "
        "FROM entry e LEFT JOIN album a ON a.id = e.album_id "
        "WHERE e.status = 'published' AND e.published_at > ? ORDER BY e.published_at DESC LIMIT 60"
    ).bind(since_cmp).all())
    notes = []
    try:
        notes = db._to_list(await env.cms.prepare(
            "SELECT id, body, published_at FROM note WHERE status = 'published' AND published_at > ? "
            "ORDER BY published_at DESC LIMIT 10").bind(since_cmp).all())
    except Exception:
        pass

    skip = set(exclude_ids) if exclude_kind != "note" else set()
    skip_notes = set(exclude_ids) if exclude_kind == "note" else set()
    lines = []
    albums = {}
    for r in rows:
        if r["id"] in skip:
            continue
        if r["type"] == "photo" and r.get("album_id"):
            albums.setdefault(r["album_id"], {"album_id": r["album_id"], "name": r["album_name"], "n": 0})
            albums[r["album_id"]]["n"] += 1
            continue
        if r["type"] == "post":
            lines.append(("§", r.get("title") or "Sin título", entry_url(env, "post", r), ", un escrito."))
        elif r["type"] == "photo":
            lines.append(("▣", r.get("title") or "Una foto", entry_url(env, "photo", r), ", una foto suelta."))
        elif r["type"] == "video":
            lines.append(("▶", r.get("title") or "Un video", entry_url(env, "video", r), ", un video."))
    for a in albums.values():
        n = a["n"]
        lines.append(("▣", f"{n} foto{'s' if n != 1 else ''} en {a['name']}",
                      entry_url(env, "album", a), "."))
    for n in notes:
        if n["id"] in skip_notes:
            continue
        lines.append(("—", "Una nota", entry_url(env, "note", n), ": " + plain(n.get("body"), 90)))
    return lines[:8]


# --- plantilla ----------------------------------------------------------------------

def _feature(env, kind, items):
    """(meta, titulo, resumen_html, resumen_texto, imagen, boton, url, asunto)."""
    first = items[0]
    if kind == "post":
        body = first.get("body") or first.get("description")
        date = fmt_date(first.get("published_at") or first.get("created_at"))
        meta = f"§ escrito · {date} · ~{read_minutes(body)} min"
        title = first.get("title") or "Sin título"
        summary = plain(body, 240)
        return (meta, title, summary, None, "leer en la página →",
                entry_url(env, "post", first), f"Nuevo escrito: {title}")
    if kind == "photo" and len(items) > 1:
        album = first.get("album_name")
        title = f"{len(items)} fotos" + (f" en {album}" if album else " nuevas")
        date = fmt_date(first.get("published_at") or first.get("created_at") or first.get("taken_at"))
        meta = f"▣ fotos · {date}"
        url = entry_url(env, "album", first) if album else entry_url(env, "photo", first)
        return (meta, title, plain(first.get("description"), 240), media_url(env, first.get("file_path")),
                "ver las fotos →", url, title[0].upper() + title[1:])
    if kind in ("photo", "video"):
        label = "foto" if kind == "photo" else "video"
        date = fmt_date(first.get("published_at") or first.get("taken_at") or first.get("created_at"))
        meta = f"{'▣' if kind == 'photo' else '▶'} {label} · {date}"
        title = first.get("title") or ("Una foto nueva" if kind == "photo" else "Un video nuevo")
        image = media_url(env, first.get("file_path")) if kind == "photo" else None
        return (meta, title, plain(first.get("description"), 240), image, f"ver el {label} →" if kind == "video" else "ver la foto →",
                entry_url(env, kind, first), f"Nueva foto: {title}" if kind == "photo" else f"Nuevo video: {title}")
    # note
    date = fmt_date(first.get("published_at") or first.get("created_at"))
    return (f"— nota · {date}", "Una nota", plain(first.get("body"), 500),
            media_url(env, first.get("file_path")), "ver en la página →",
            entry_url(env, "note", first), "Una nota nueva")


def render(env, kind, items, also, *, intro=None, subject=None):
    """Devuelve (subject, html, text). El html y el text llevan
    {{UNSUBSCRIBE_URL}} para reemplazar por suscriptor."""
    meta, title, summary, image, button, url, default_subject = _feature(env, kind, items)
    # Una sola linea (CMS-08 en docs/seguridad.md): el asunto sale del titulo o del campo `subject`
    # y un \r\n en un asunto es un riesgo innecesario si cambia el transporte.
    subject = " ".join((subject or "").split()) or " ".join(default_subject.split())
    host = site_base(env).split("://", 1)[-1]
    guestbook = _env(env, "GUESTBOOK_URL", site_base(env) + "/visitas.html")
    intro_text = (intro or "Hola. Publiqué algo nuevo:").strip()
    preheader = plain(summary, 140) or title

    img_html = ""
    if image:
        img_html = (f'<a href="{esc(url)}"><img src="{esc(image)}" alt="{esc(title)}" width="508" '
                    f'style="display:block;width:100%;max-width:508px;height:auto;border:2px solid #000000;margin:0 0 14px"></a>')
    summary_html = ""
    if summary:
        summary_html = (f'<p style="margin:0 0 16px;font-family:{SERIF};font-size:18px;line-height:1.5">'
                        f'{esc(summary)}</p>')
    also_html = ""
    if also:
        lis = "".join(
            f'<li style="margin:0 0 4px">{esc(icon)} <a href="{esc(link)}" style="color:#000000;text-decoration:underline">'
            f'{esc(label)}</a>{esc(tail)}</li>'
            for icon, label, link, tail in also)
        also_html = (
            f'<h2 style="margin:24px 0 8px;font-size:13px;letter-spacing:0.08em;border-bottom:2px solid #000000;'
            f'padding-bottom:4px;font-family:{MONO}">TAMBIÉN SUBÍ DESDE EL ÚLTIMO CORREO</h2>'
            f'<ul style="margin:0;padding-left:20px">{lis}</ul>')

    html = f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(subject)}</title></head>
<body style="margin:0;padding:0;background:#EEEEEE">
<div style="display:none;max-height:0;overflow:hidden;opacity:0">{esc(preheader)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#EEEEEE">
<tr><td align="center" style="padding:24px 12px 32px">
<table role="presentation" width="560" cellpadding="0" cellspacing="0" style="width:100%;max-width:560px;background:#FFFFFF;border:2px solid #000000;font-family:{MONO};color:#000000;font-size:16px;line-height:1.55">
<tr><td style="padding:14px 24px;border-bottom:2px solid #000000;font-size:14px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
<td style="font-family:{MONO};font-size:14px"><strong>{esc(host)}</strong></td>
<td align="right" style="font-family:{MONO};font-size:14px"><a href="{esc(url)}" style="color:#000000;text-decoration:underline">ver en la página</a></td>
</tr></table></td></tr>
<tr><td style="padding:24px">
<p style="margin:0 0 16px">{esc(intro_text)}</p>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border:2px solid #000000"><tr><td style="padding:20px">
<div style="font-size:13px">{esc(meta)}</div>
<h1 style="margin:6px 0 10px;font-size:30px;line-height:1.1;letter-spacing:-0.04em;font-family:{MONO}">{esc(title)}<span style="color:{ACCENT}">_</span></h1>
{img_html}{summary_html}<a href="{esc(url)}" style="display:inline-block;background:{ACCENT};color:#FFFFFF;text-decoration:none;font-weight:700;padding:12px 18px">{esc(button)}</a>
</td></tr></table>
{also_html}
<p style="margin:24px 0 0">¿Quieres decirme algo? Responde este correo y me llega a mí, o firma el <a href="{esc(guestbook)}" style="color:#000000;text-decoration:underline">libro de visitas</a>.</p>
<p style="margin:12px 0 0">— Javier</p>
</td></tr></table>
<table role="presentation" width="560" cellpadding="0" cellspacing="0" style="width:100%;max-width:560px"><tr>
<td style="padding:14px 0 0;font-family:{MONO};font-size:12px;line-height:1.6;color:#000000">
Te llega porque te suscribiste en {esc(host)}. Te escribo solo cuando publico algo.<br>
<a href="{UNSUB_PLACEHOLDER}" style="color:#000000;text-decoration:underline">darme de baja (un clic)</a>
</td></tr></table>
</td></tr></table>
</body></html>"""

    text_lines = [intro_text, "", meta, title, ""]
    if summary:
        text_lines += [summary, ""]
    text_lines += [f"{button.replace(' →', '')}: {url}", ""]
    if also:
        text_lines.append("TAMBIÉN SUBÍ DESDE EL ÚLTIMO CORREO")
        text_lines += [f"{icon} {label}{tail} {link}" for icon, label, link, tail in also]
        text_lines.append("")
    text_lines += ["¿Quieres decirme algo? Responde este correo o firma el libro de visitas:",
                   guestbook, "", "— Javier", "", "---",
                   f"Te llega porque te suscribiste en {host}. Te escribo solo cuando publico algo.",
                   f"Darme de baja: {UNSUB_PLACEHOLDER}"]
    return subject, html, "\n".join(text_lines)


async def build(env, kind, ids, *, intro=None, subject=None):
    kind, items = await load_content(env, kind, ids)
    also = await _since_last(env, kind, [i["id"] for i in items])
    return kind, items, render(env, kind, items, also, intro=intro, subject=subject)


# --- envio ------------------------------------------------------------------------------

def _personalize(s, token, env):
    return s.replace(UNSUB_PLACEHOLDER, unsubscribe_url(env, token) if token else site_base(env))


def _list_headers(env, token):
    url = unsubscribe_url(env, token)
    return {
        "List-Unsubscribe": f"<{url}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        "List-Id": f"Javier Fuenzalida <newsletter.{site_base(env).split('://', 1)[-1]}>",
    }


async def notify_entry(env, kind, ids, intro=None, subject=None, force=False):
    """Crea la campana para una publicacion y manda el primer lote.

    Si ya hubo un aviso para el mismo contenido devuelve ese, salvo force=True.
    """
    kind, items, (subject, html, text) = await build(env, kind, ids, intro=intro, subject=subject)
    ref_id = items[0]["id"]
    ref_ids = ",".join(str(i["id"]) for i in items)

    if not force:
        existing = db._to_dict(await env.cms.prepare(
            "SELECT id FROM newsletter_campaign WHERE kind = ? AND ref_ids = ? ORDER BY id DESC LIMIT 1"
        ).bind(kind, ref_ids).first())
        if existing:
            summary = await campaign_summary(env, existing["id"])
            summary["already"] = True
            return summary

    created = _now()
    await env.cms.prepare(
        "INSERT INTO newsletter_campaign (kind, ref_id, ref_ids, subject, html, text, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)"
    ).bind(kind, ref_id, ref_ids, subject, html, text, created).run()
    campaign = db._to_dict(await env.cms.prepare(
        "SELECT id FROM newsletter_campaign WHERE kind = ? AND ref_ids = ? AND created_at = ? "
        "ORDER BY id DESC LIMIT 1").bind(kind, ref_ids, created).first())
    cid = campaign["id"]

    await env.cms.prepare(
        "INSERT OR IGNORE INTO newsletter_delivery (campaign_id, subscriber_id) "
        "SELECT ?, id FROM subscriber WHERE status = 'active'"
    ).bind(cid).run()
    await env.cms.prepare(
        "UPDATE newsletter_campaign SET total = "
        "(SELECT COUNT(*) FROM newsletter_delivery WHERE campaign_id = ?) WHERE id = ?"
    ).bind(cid, cid).run()

    await process_batch(env, cid)
    return await campaign_summary(env, cid)


async def send_test(env, kind, ids, to, intro=None, subject=None):
    _, _, (subject, html, text) = await build(env, kind, ids, intro=intro, subject=subject)
    return await mailer.send(env, to=to, subject="[prueba] " + subject,
                             html=_personalize(html, None, env), text=_personalize(text, None, env))


async def _finish_if_done(env, cid):
    left = db._to_dict(await env.cms.prepare(
        "SELECT COUNT(*) AS n FROM newsletter_delivery WHERE campaign_id = ? AND status IN ('pending', 'sending')"
    ).bind(cid).first())
    if left and left["n"] == 0:
        await env.cms.prepare(
            "UPDATE newsletter_campaign SET status = 'sent', finished_at = COALESCE(finished_at, ?) WHERE id = ?"
        ).bind(_now(), cid).run()


async def process_batch(env, campaign_id=None, limit=None):
    """Manda hasta `limit` entregas pendientes (de una campana o de todas).
    Devuelve cuantas mando. Para en errores de cuota o de configuracion: lo
    pendiente queda para la proxima vuelta del cron."""
    limit = limit or int(_env(env, "NEWSLETTER_BATCH", str(DEFAULT_BATCH)))

    # Entregas que quedaron tomadas por una invocacion que murio.
    await env.cms.prepare(
        "UPDATE newsletter_delivery SET status = 'pending', claimed_at = NULL "
        "WHERE status = 'sending' AND claimed_at < ?").bind(_ago(minutes=STALE_CLAIM_MIN)).run()

    where = "d.status = 'pending'" + (" AND d.campaign_id = ?" if campaign_id else "")
    params = [campaign_id] if campaign_id else []
    rows = db._to_list(await env.cms.prepare(
        "SELECT d.campaign_id, d.subscriber_id, s.email, s.token, s.status AS sub_status "
        f"FROM newsletter_delivery d JOIN subscriber s ON s.id = d.subscriber_id WHERE {where} "
        "ORDER BY d.campaign_id, d.subscriber_id LIMIT ?").bind(*params, limit).all())

    campaigns = {}
    sent = 0
    touched = set()
    for r in rows:
        cid, sid = r["campaign_id"], r["subscriber_id"]
        touched.add(cid)
        if r["sub_status"] != "active":
            await env.cms.prepare(
                "UPDATE newsletter_delivery SET status = 'skipped' WHERE campaign_id = ? AND subscriber_id = ?"
            ).bind(cid, sid).run()
            continue
        claim = await env.cms.prepare(
            "UPDATE newsletter_delivery SET status = 'sending', claimed_at = ? "
            "WHERE campaign_id = ? AND subscriber_id = ? AND status = 'pending'"
        ).bind(_now(), cid, sid).run()
        meta = getattr(claim, "meta", None)
        if meta is not None and getattr(meta, "changes", 1) == 0:
            continue  # otra invocacion la tomo
        if cid not in campaigns:
            campaigns[cid] = db._to_dict(await env.cms.prepare(
                "SELECT subject, html, text FROM newsletter_campaign WHERE id = ?").bind(cid).first())
        c = campaigns[cid]
        try:
            message_id = await mailer.send(
                env, to=r["email"], subject=c["subject"],
                html=_personalize(c["html"], r["token"], env),
                text=_personalize(c["text"], r["token"], env),
                headers=_list_headers(env, r["token"]))
        except mailer.SendError as e:
            if e.code in _STOP_CODES:
                await env.cms.prepare(
                    "UPDATE newsletter_delivery SET status = 'pending', claimed_at = NULL, error = ? "
                    "WHERE campaign_id = ? AND subscriber_id = ?").bind(e.code, cid, sid).run()
                print(f"newsletter: envio detenido ({e.code})")
                break
            await env.cms.prepare(
                "UPDATE newsletter_delivery SET status = 'failed', error = ? "
                "WHERE campaign_id = ? AND subscriber_id = ?").bind(e.code, cid, sid).run()
            await env.cms.prepare(
                "UPDATE newsletter_campaign SET failed_count = failed_count + 1 WHERE id = ?").bind(cid).run()
            continue
        await env.cms.prepare(
            "UPDATE newsletter_delivery SET status = 'sent', message_id = ?, sent_at = ?, error = NULL "
            "WHERE campaign_id = ? AND subscriber_id = ?").bind(message_id, _now(), cid, sid).run()
        await env.cms.prepare(
            "UPDATE newsletter_campaign SET sent_count = sent_count + 1 WHERE id = ?").bind(cid).run()
        sent += 1

    for cid in touched | ({campaign_id} if campaign_id else set()):
        await _finish_if_done(env, cid)
    return sent


async def purgar_vencidos(env):
    """Borra datos que ya no sirven (API-09 y API-11 en docs/seguridad.md): el registro
    de confirmaciones de mas de 2 dias y las suscripciones que nunca se confirmaron en
    30 dias (su enlace vencio a los 7). Son datos personales sin consentimiento."""
    await env.cms.prepare(
        "DELETE FROM newsletter_confirm_log WHERE sent_at < ?").bind(_ago(days=2)).run()
    await env.cms.prepare(
        "DELETE FROM subscriber WHERE status = 'pending' AND created_at < ?").bind(_ago(days=30)).run()


async def run_scheduled(env):
    """Para el cron: purga lo vencido y vacia la cola por lotes."""
    try:
        await purgar_vencidos(env)
    except Exception as e:  # p. ej. falta aplicar la tabla nueva: no debe frenar los envios
        print(f"newsletter: no se pudo purgar ({e})")
    return await process_batch(env)


async def campaign_summary(env, cid):
    c = db._to_dict(await env.cms.prepare(
        "SELECT id, kind, ref_id, ref_ids, subject, status, total, sent_count, failed_count, "
        "created_at, finished_at FROM newsletter_campaign WHERE id = ?").bind(cid).first())
    if c is None:
        return None
    pending = db._to_dict(await env.cms.prepare(
        "SELECT COUNT(*) AS n FROM newsletter_delivery WHERE campaign_id = ? AND status IN ('pending', 'sending')"
    ).bind(cid).first())
    c["pending"] = pending["n"] if pending else 0
    c["ref_ids"] = [int(x) for x in (c.get("ref_ids") or "").split(",") if x]
    return c


# --- endpoints JSON (detras de Cloudflare Access, como todo el CMS) ----------------------

class Compose(BaseModel):
    kind: str
    ids: list[int] | int
    intro: str | None = None
    subject: str | None = None
    test_to: str | None = None
    force: bool = False


def _http_error(e):
    if isinstance(e, LookupError):
        return HTTPException(404, str(e))
    return HTTPException(400, str(e))


@router.get("/stats")
async def stats(request: Request):
    env = request.scope["env"]
    counts = {r["status"]: r["n"] for r in db._to_list(await env.cms.prepare(
        "SELECT status, COUNT(*) AS n FROM subscriber GROUP BY status").all())}
    last = db._to_dict(await env.cms.prepare(
        "SELECT MAX(created_at) AS at FROM newsletter_campaign").first())
    sending = db._to_list(await env.cms.prepare(
        "SELECT id FROM newsletter_campaign WHERE status = 'sending' ORDER BY id").all())
    return {
        "subscribers": counts.get("active", 0),
        "pending_confirmation": counts.get("pending", 0),
        "unsubscribed": counts.get("unsubscribed", 0),
        "last_sent_at": (last or {}).get("at"),
        "sending": [await campaign_summary(env, r["id"]) for r in sending],
    }


@router.get("/subscribers")
async def subscribers(request: Request, status: str = "active", limit: int = 200, offset: int = 0):
    env = request.scope["env"]
    res = await env.cms.prepare(
        "SELECT id, email, status, created_at, confirmed_at, unsubscribed_at FROM subscriber "
        "WHERE status = ? ORDER BY id DESC LIMIT ? OFFSET ?").bind(status, max(1, min(limit, 500)), max(0, offset)).all()
    return db._to_list(res)


@router.post("/preview")
async def preview(request: Request, data: Compose):
    env = request.scope["env"]
    try:
        _, _, (subject, html, text) = await build(env, data.kind, data.ids, intro=data.intro, subject=data.subject)
    except (ValueError, LookupError) as e:
        raise _http_error(e)
    return {"subject": subject, "html": _personalize(html, None, env), "text": _personalize(text, None, env)}


@router.post("/send")
async def send(request: Request, data: Compose):
    """Con test_to manda una sola prueba a esa direccion; sin test_to avisa a
    todos los suscriptores activos."""
    env = request.scope["env"]
    try:
        if data.test_to:
            message_id = await send_test(env, data.kind, data.ids, data.test_to.strip(),
                                         intro=data.intro, subject=data.subject)
            return {"ok": True, "test": True, "message_id": message_id}
        return await notify_entry(env, data.kind, data.ids, intro=data.intro,
                                  subject=data.subject, force=data.force)
    except (ValueError, LookupError) as e:
        raise _http_error(e)
    except mailer.SendError as e:
        raise HTTPException(502, f"Email Service: {e.code}")


@router.get("/campaigns")
async def campaigns(request: Request, limit: int = 20):
    env = request.scope["env"]
    rows = db._to_list(await env.cms.prepare(
        "SELECT id FROM newsletter_campaign ORDER BY id DESC LIMIT ?").bind(max(1, min(limit, 100))).all())
    return [await campaign_summary(env, r["id"]) for r in rows]


@router.post("/campaigns/{campaign_id}/process")
async def process(request: Request, campaign_id: int):
    """Manda el siguiente lote ahora, sin esperar al cron."""
    env = request.scope["env"]
    if await campaign_summary(env, campaign_id) is None:
        raise HTTPException(404, "No existe")
    await process_batch(env, campaign_id)
    return await campaign_summary(env, campaign_id)
