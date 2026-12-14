"""mailer.py: envio por la API REST de Email Sending."""

import asyncio

import pytest

import mailer


def send(env, **kw):
    args = {"to": "a@x.cl", "subject": "Hola", "html": "<p>hola</p>", "text": "hola"}
    args.update(kw)
    return asyncio.run(mailer.send(env, **args))


def test_message_uses_rest_api_shape(env):
    env.NEWSLETTER_REPLY_TO = "yo@x.cl"
    send(env, headers={"List-Unsubscribe": "<https://x>"})
    msg = env.EMAIL.sent[0]
    assert msg["from"] == {"address": "newsletter@javierfuenzam.com", "name": "Javier Fuenzalida"}
    assert msg["reply_to"] == "yo@x.cl"
    assert msg["headers"] == {"List-Unsubscribe": "<https://x>"}


def test_error_code_comes_from_api_errors(env):
    env.EMAIL.fail_with = "E_SENDER_NOT_VERIFIED"
    with pytest.raises(mailer.SendError) as e:
        send(env)
    assert e.value.code == "E_SENDER_NOT_VERIFIED"


def test_error_code_fallbacks():
    assert mailer.error_code(429, None) == "E_RATE_LIMIT_EXCEEDED"
    assert mailer.error_code(403, {"errors": [{"code": 10000, "message": "Authentication error"}]}) == "HTTP_403"


def test_not_configured_without_token(env):
    env.EMAIL_API_TOKEN = ""
    assert not mailer.configured(env)
    with pytest.raises(mailer.SendError) as e:
        send(env)
    assert e.value.code == "E_NOT_CONFIGURED" and env.EMAIL.sent == []


def test_permanent_bounce_is_an_error(env, monkeypatch):
    async def bounce(env, msg):
        return 200, {"success": True, "result": {"delivered": [], "queued": [], "permanent_bounces": ["a@x.cl"]}}
    monkeypatch.setattr(mailer, "_post", bounce)
    with pytest.raises(mailer.SendError) as e:
        send(env)
    assert e.value.code == "E_DELIVERY_FAILED"


def test_accepts_cms_secret_name(env):
    env.EMAIL_API_TOKEN = ""
    env.EMAI_API_TOKEN = "token-del-cms"
    assert mailer.api_token(env) == "token-del-cms" and mailer.configured(env)
    send(env)
    assert len(env.EMAIL.sent) == 1
