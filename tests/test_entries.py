"""Lo que antes solo hacia el panel completo, ahora en /app/api: editar,
borrar, acciones en lote, videos y detalles por foto."""

import pytest


class FakeBucket:
    def __init__(self):
        self.deleted = []

    async def delete(self, key):
        self.deleted.append(key)


@pytest.fixture
def bucket(env):
    env.cms_media = FakeBucket()
    return env.cms_media


def _photos(client, **extra):
    files = [
        {"key": "a.jpg", "name": "a.jpg", "title": "Bici", "description": "en la plaza", "tags": ["calle"]},
        {"key": "b.jpg", "name": "b.jpg", "title": "Perro"},
    ]
    r = client.post("/app/api/photos", json={"files": files, "text": "rollo de julio", "tags": "fotos", **extra})
    assert r.status_code == 200
    return r.json()["ids"]


def test_batch_photos_keep_their_own_description_and_tags(client):
    a, b = _photos(client)
    fa, fb = client.get(f"/app/api/entries/{a}").json(), client.get(f"/app/api/entries/{b}").json()
    assert fa["description"] == "en la plaza" and sorted(fa["tags"]) == ["calle", "fotos"]
    assert fb["description"] == "rollo de julio" and fb["tags"] == ["fotos"]
    assert fa["url"] == "https://media.example/a.jpg"


def test_edit_photo_like_the_panel_and_tags_are_saved(client, env):
    a, _ = _photos(client)
    r = client.put(f"/app/api/entries/{a}", json={
        "title": "Bici roja", "description": "nueva", "slug": "bici-roja", "taken_at": "2023-05-01",
        "camera_model": "Pentax", "film_stock": "Portra 400", "album": "Rollo 9", "tags": ["rojo", "calle"],
        "status": "draft"})
    assert r.status_code == 200
    e = r.json()
    assert (e["title"], e["slug"], e["album_name"], e["is_analog"], e["status"]) == \
        ("Bici roja", "bici-roja", "Rollo 9", 1, "draft")
    assert sorted(e["tags"]) == ["calle", "rojo"]
    # la etiqueta "fotos" quedo sin entradas de esta foto, pero la otra la usa
    assert env.cms.conn.execute("SELECT COUNT(*) FROM tag WHERE name = 'fotos'").fetchone()[0] == 1


def test_slug_taken_by_another_entry_is_an_error(client):
    a, b = _photos(client)
    slug_a = client.get(f"/app/api/entries/{a}").json()["slug"]
    r = client.put(f"/app/api/entries/{b}", json={"title": "x", "slug": slug_a})
    assert r.status_code == 400 and slug_a in r.json()["detail"]
    # el propio slug si se puede repetir
    assert client.put(f"/app/api/entries/{a}", json={"title": "x", "slug": slug_a}).status_code == 200


def test_publishing_a_draft_entry_can_notify(client, env):
    env.cms.conn.execute("INSERT INTO subscriber (email, token, status) VALUES ('a@x.cl', 't', 'active')")
    env.cms.conn.commit()
    a, = client.post("/app/api/photos", json={"files": [{"key": "c.jpg", "title": "C"}], "status": "draft"}).json()["ids"]
    r = client.put(f"/app/api/entries/{a}", json={"title": "C", "status": "published", "notify": True})
    assert r.json()["notified"] is True and r.json()["published_at"]
    assert len(env.EMAIL.sent) == 1


def test_delete_entry_removes_file(client, bucket):
    a, _ = _photos(client)
    assert client.delete(f"/app/api/entries/{a}").json() == {"ok": True}
    assert bucket.deleted == ["a.jpg"]
    assert client.get(f"/app/api/entries/{a}").status_code == 404


def test_bulk_actions_on_entries_and_notes(client, bucket, env):
    a, b = _photos(client)
    n = client.post("/app/api/notes", json={"body": "hola"}).json()["id"]
    r = client.post("/app/api/entries/bulk", json={"action": "draft", "entries": [a, b], "notes": [n]})
    assert r.json() == {"ok": True, "count": 3}
    assert {x["status"] for x in env.cms.conn.execute("SELECT status FROM entry").fetchall()} == {"draft"}
    assert client.get(f"/app/api/notes/{n}").json()["status"] == "draft"

    client.post("/app/api/entries/bulk", json={"action": "publish", "entries": [a], "notes": [n]})
    assert client.get(f"/app/api/entries/{a}").json()["status"] == "published"

    client.post("/app/api/entries/bulk", json={"action": "delete", "entries": [a, b], "notes": [n]})
    assert sorted(bucket.deleted) == ["a.jpg", "b.jpg"]
    assert env.cms.conn.execute("SELECT COUNT(*) FROM entry").fetchone()[0] == 0
    assert client.get(f"/app/api/notes/{n}").status_code == 404


def test_bulk_rejects_unknown_action(client):
    assert client.post("/app/api/entries/bulk", json={"action": "x", "entries": [1]}).status_code == 400


def test_upload_video(client):
    r = client.post("/app/api/videos", json={
        "file": {"key": "v.mp4", "name": "playa.mp4", "size": 1000, "width": 1920, "height": 1080, "duration": 12},
        "title": "Playa", "tags": ["mar"], "album": "Verano"})
    assert r.status_code == 200
    v = client.get(f"/app/api/entries/{r.json()['id']}").json()
    assert (v["type"], v["duration"], v["status"], v["album_name"]) == ("video", 12, "published", "Verano")


def test_post_with_hand_written_slug(client):
    r = client.post("/app/api/posts", json={"title": "Hola mundo", "body": "x", "slug": "Mi Dirección", "status": "draft"})
    assert r.json()["slug"] == "mi-direccion"
    pid = r.json()["id"]
    r = client.put(f"/app/api/posts/{pid}", json={"title": "Hola", "body": "x", "tags": "a, b", "status": "draft"})
    assert r.json()["slug"] == "hola"
    assert sorted(client.get(f"/app/api/posts/{pid}").json()["tags"]) == ["a", "b"]


def test_entry_routes_require_access(anon):
    assert anon.get("/app/api/entries/1").status_code == 401
    assert anon.post("/app/api/entries/bulk", json={}).status_code == 401
    assert anon.post("/app/api/videos", json={}).status_code == 401


def test_newsletter_plain_text_drops_format_marks():
    import newsletter
    assert newsletter.plain("Hoy **leí** ~~poco~~ ==mucho== y _más_.") == "Hoy leí poco mucho y más."
