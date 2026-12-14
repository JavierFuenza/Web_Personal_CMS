"""Envio de correo con Cloudflare Email Sending, por su API REST.

No usa el binding `send_email`: llamar `env.EMAIL.send(...)` desde Python
Workers falla con `TypeError: Result should have type "object" not "function"`
(reproducido en dic-2026 con el binding remoto y con el simulador local, con
dict, con to_js y con JSON.parse). La API REST es la misma que usa
`wrangler email sending send`, que si funciona.

Configuracion:
  CF_ACCOUNT_ID    variable: id de la cuenta de Cloudflare
  EMAIL_API_TOKEN  secret: token con permiso de Email Sending
                   (npx wrangler secret put EMAIL_API_TOKEN). En el Worker del
                   CMS quedo guardado como EMAI_API_TOKEN y se acepta tambien.
  NEWSLETTER_FROM, NEWSLETTER_FROM_NAME, NEWSLETTER_REPLY_TO (opcional)

Este archivo es igual en Api-Web-Personal y Web_Personal_CMS.
"""

import json
import re

API_URL = "https://api.cloudflare.com/client/v4/accounts/{account}/email/sending/send"
_CODE_RE = re.compile(r"\bE_[A-Z_]+\b")


class SendError(Exception):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code


def _get(env, name, default=None):
    value = getattr(env, name, None)
    return value if value not in (None, "") else default


def account_id(env):
    return _get(env, "CF_ACCOUNT_ID") or _get(env, "R2_ACCOUNT_ID")


def api_token(env):
    # El secret del CMS quedo guardado como EMAI_API_TOKEN (sin la L).
    return _get(env, "EMAIL_API_TOKEN") or _get(env, "EMAI_API_TOKEN")


def configured(env):
    """True si hay con que mandar correo (cuenta, token y remitente)."""
    return bool(account_id(env) and api_token(env) and _get(env, "NEWSLETTER_FROM"))


def sender(env):
    """Remitente en el formato de la API REST: {address, name} o solo el correo."""
    address = _get(env, "NEWSLETTER_FROM")
    name = _get(env, "NEWSLETTER_FROM_NAME")
    return {"address": address, "name": name} if name else address


def build_message(env, *, to, subject, html, text, headers=None, reply_to=None):
    msg = {"from": sender(env), "to": to, "subject": subject, "html": html, "text": text}
    reply_to = reply_to or _get(env, "NEWSLETTER_REPLY_TO")
    if reply_to:
        msg["reply_to"] = reply_to
    if headers:
        msg["headers"] = headers
    return msg


def error_code(status, body):
    """Codigo E_* de la respuesta de error, o uno que describa el status."""
    for e in (body or {}).get("errors") or []:
        found = _CODE_RE.search(f"{e.get('code', '')} {e.get('message', '')}")
        if found:
            return found.group(0)
    if status == 429:
        return "E_RATE_LIMIT_EXCEEDED"
    return f"HTTP_{status}"


async def _post(env, msg):
    """POST a la API REST. Devuelve (status, cuerpo JSON). Las pruebas lo reemplazan."""
    from pyodide.http import pyfetch

    resp = await pyfetch(
        API_URL.format(account=account_id(env)),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_token(env)}",
            "Content-Type": "application/json",
        },
        body=json.dumps(msg),
    )
    try:
        body = await resp.json()
    except Exception:
        body = None
    return resp.status, body


async def send(env, *, to, subject, html, text, headers=None, reply_to=None):
    """Manda un correo. Devuelve el id del mensaje si la API lo da. Lanza SendError si falla."""
    if not configured(env):
        raise SendError("E_NOT_CONFIGURED", "Faltan CF_ACCOUNT_ID, EMAIL_API_TOKEN o NEWSLETTER_FROM")
    msg = build_message(env, to=to, subject=subject, html=html, text=text,
                        headers=headers, reply_to=reply_to)
    try:
        status, body = await _post(env, msg)
    except Exception as e:
        raise SendError("E_NETWORK", str(e)) from e
    if status >= 300 or not (body or {}).get("success"):
        detail = "; ".join(str(e.get("message")) for e in (body or {}).get("errors") or [])
        raise SendError(error_code(status, body), detail or f"HTTP {status}")
    result = body.get("result") or {}
    if result.get("permanent_bounces"):
        raise SendError("E_DELIVERY_FAILED", "Rebote permanente: " + ", ".join(result["permanent_bounces"]))
    return result.get("message_id") or result.get("messageId")
