"""Envio de correo con Cloudflare Email Service (binding `send_email`).

El binding es JS: `env.EMAIL.send({...})`. Desde Python hay que convertir el
dict a un objeto JS (to_js + Object.fromEntries); fuera del runtime de Workers
(tests) se pasa el dict tal cual.

Docs: https://developers.cloudflare.com/email-service/api/send-emails/workers-api/
"""


def _to_js(obj):
    try:
        from pyodide.ffi import to_js
        from js import Object
    except ImportError:  # tests locales con CPython
        return obj
    return to_js(obj, dict_converter=Object.fromEntries)


def _get(env, name, default=None):
    value = getattr(env, name, None)
    return value if value not in (None, "") else default


def sender(env):
    """Remitente: {email, name} o solo el correo si no hay nombre."""
    email = _get(env, "NEWSLETTER_FROM")
    name = _get(env, "NEWSLETTER_FROM_NAME")
    if not email:
        raise RuntimeError("Falta la variable NEWSLETTER_FROM")
    return {"email": email, "name": name} if name else email


class SendError(Exception):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code


async def send(env, *, to, subject, html, text, headers=None, reply_to=None):
    """Manda un correo. Devuelve el messageId. Lanza SendError si falla."""
    msg = {
        "to": to,
        "from": sender(env),
        "subject": subject,
        "html": html,
        "text": text,
    }
    reply_to = reply_to or _get(env, "NEWSLETTER_REPLY_TO")
    if reply_to:
        msg["replyTo"] = reply_to
    if headers:
        msg["headers"] = headers
    try:
        result = await env.EMAIL.send(_to_js(msg))
    except Exception as e:  # JsException con .code en el runtime
        code = getattr(e, "code", None)
        if code is None:
            js_error = getattr(e, "js_error", None)
            code = getattr(js_error, "code", None) if js_error is not None else None
        raise SendError(code or "E_UNKNOWN", str(e)) from e
    message_id = getattr(result, "messageId", None)
    if message_id is None and isinstance(result, dict):
        message_id = result.get("messageId")
    return message_id
