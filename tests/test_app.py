"""La app del telefono (/app/api) junto con la moderacion y el newsletter."""

import pytest


@pytest.mark.parametrize("path", [
    "/app/api/me",
    "/app/api/feed",
    "/app/api/guestbook",
    "/app/api/newsletter/stats",
])
def test_app_routes_require_access_header(anon, path):
    assert anon.get(path).status_code == 401


def test_newsletter_send_requires_access_header(anon, env):
    env.cms.conn.execute("INSERT INTO subscriber (email, token, status) VALUES ('a@x.cl', 't', 'active')")
    env.cms.conn.commit()
    r = anon.post("/app/api/newsletter/send", json={"kind": "note", "ids": [1]})
    assert r.status_code == 401
    assert env.EMAIL.sent == []


def test_publish_note_and_notify_subscribers(client, env):
    env.cms.conn.execute("INSERT INTO subscriber (email, token, status) VALUES ('a@x.cl', 't', 'active')")
    env.cms.conn.commit()
    r = client.post("/app/api/notes", json={"body": "Probando la app", "notify": True})
    assert r.status_code == 200 and r.json()["notified"] is True
    assert [m["to"] for m in env.EMAIL.sent] == ["a@x.cl"]
    assert "#nota-" in env.EMAIL.sent[0]["text"]


def test_draft_note_does_not_notify(client, env):
    env.cms.conn.execute("INSERT INTO subscriber (email, token, status) VALUES ('a@x.cl', 't', 'active')")
    env.cms.conn.commit()
    r = client.post("/app/api/notes", json={"body": "Borrador", "status": "draft", "notify": True})
    assert r.json()["notified"] is False and env.EMAIL.sent == []


def test_newsletter_refuses_unpublished_content(client, env):
    env.cms.conn.execute("INSERT INTO entry (type, title, body, slug, status) "
                         "VALUES ('post', 'Borrador', 'x', 'borrador', 'draft')")
    env.cms.conn.commit()
    r = client.post("/app/api/newsletter/preview", json={"kind": "post", "ids": [1]})
    assert r.status_code == 400 and "no está publicado" in r.json()["detail"]


def test_publish_post_sets_published_at(client, env):
    r = client.post("/app/api/posts", json={"title": "Ansias de crear", "body": "## Hola", "status": "published",
                                            "tags": "vida, Fotos"})
    assert r.status_code == 200 and r.json()["slug"] == "ansias-de-crear"
    row = env.cms.conn.execute("SELECT status, published_at FROM entry WHERE id = ?", (r.json()["id"],)).fetchone()
    assert row["status"] == "published" and row["published_at"]


def test_ahora_roundtrip(client):
    r = client.put("/app/api/ahora", json={"lines": ["leyendo", "  ", "revelando un rollo"]})
    assert r.status_code == 200 and r.json()["lines"] == ["leyendo", "revelando un rollo"]
    assert client.get("/app/api/ahora").json()["lines"] == ["leyendo", "revelando un rollo"]
