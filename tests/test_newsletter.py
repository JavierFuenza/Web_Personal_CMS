import asyncio
from datetime import datetime, timedelta, timezone

import newsletter


def recent(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")


def setup_content(env):
    c = env.cms.conn
    c.execute("INSERT INTO album (name) VALUES ('Valparaíso')")
    c.execute("INSERT INTO entry (type, title, body, slug, status, published_at) VALUES "
              "('post', 'Ansias de crear', '## Hola\nCreo que siempre he tenido **algo** dentro mío.', "
              "'ansias-de-crear', 'published', '2026-07-03T10:00:00')")
    # Lo demas se publico hace poco (entra en 'tambien subi').
    for i in range(3):
        c.execute("INSERT INTO entry (type, title, slug, file_path, album_id, status, published_at) VALUES "
                  "('photo', ?, ?, ?, 1, 'published', ?)", (f"F{i}", f"f{i}", f"k/{i}.jpg", recent(3)))
    c.execute("INSERT INTO entry (type, title, slug, file_path, status, published_at) VALUES "
              "('photo', 'Vista quemada', 'vista-quemada', 'k/v.jpg', 'published', ?)", (recent(2),))
    c.execute("INSERT INTO note (body, status, published_at) VALUES "
              "('Empecé a leer Breve historia de la filosofía', 'published', ?)", (recent(1),))
    for i in range(5):
        c.execute("INSERT INTO subscriber (email, token, status) VALUES (?, ?, ?)",
                  (f"s{i}@example.com", f"tok{i}", "active" if i < 4 else "pending"))
    c.commit()


def test_preview_renders_design(client, env):
    setup_content(env)
    r = client.post("/app/api/newsletter/preview", json={"kind": "post", "ids": 1}).json()
    assert r["subject"] == "Nuevo escrito: Ansias de crear"
    html = r["html"]
    assert "§ escrito · 03 jul 2026 · ~1 min" in html
    assert "Creo que siempre he tenido algo dentro mío." in html and "**" not in html
    assert "TAMBIÉN SUBÍ DESDE EL ÚLTIMO CORREO" in html
    assert "3 fotos en Valparaíso" in html and "Vista quemada" in html and "Una nota" in html
    assert "https://javierfuenzam.com/escrito.html?slug=ansias-de-crear" in html
    assert "{{UNSUBSCRIBE_URL}}" not in html and "{{UNSUBSCRIBE_URL}}" not in r["text"]


def test_photo_batch_is_one_notice(client, env):
    setup_content(env)
    r = client.post("/app/api/newsletter/preview", json={"kind": "photo", "ids": [2, 3, 4]}).json()
    assert r["subject"] == "3 fotos en Valparaíso"
    assert "https://media.example/k/0.jpg" in r["html"]
    assert client.post("/app/api/newsletter/preview", json={"kind": "post", "ids": [1, 2]}).status_code == 400
    assert client.post("/app/api/newsletter/preview", json={"kind": "photo", "ids": [1]}).status_code == 400
    assert client.post("/app/api/newsletter/preview", json={"kind": "post", "ids": [99]}).status_code == 404


def test_send_in_batches_until_done(client, env):
    setup_content(env)
    r = client.post("/app/api/newsletter/send", json={"kind": "post", "ids": 1}).json()
    # 4 activos, lote de 2: quedan 2 para el cron.
    assert r["total"] == 4 and r["sent_count"] == 2 and r["pending"] == 2 and r["status"] == "sending"
    msg = env.EMAIL.sent[0]
    assert msg["to"] == "s0@example.com"
    assert "https://api.javierfuenzam.com/api/newsletter/unsubscribe?token=tok0" in msg["html"]
    assert msg["headers"]["List-Unsubscribe"] == "<https://api.javierfuenzam.com/api/newsletter/unsubscribe?token=tok0>"
    assert msg["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"

    asyncio.run(newsletter.run_scheduled(env))
    stats = client.get("/app/api/newsletter/stats").json()
    assert stats["subscribers"] == 4 and stats["sending"] == [] and stats["last_sent_at"]
    camp = client.get("/app/api/newsletter/campaigns").json()[0]
    assert camp["status"] == "sent" and camp["sent_count"] == 4 and camp["pending"] == 0
    assert sorted(m["to"] for m in env.EMAIL.sent) == [f"s{i}@example.com" for i in range(4)]

    # Mismo contenido otra vez: no duplica.
    again = client.post("/app/api/newsletter/send", json={"kind": "post", "ids": 1}).json()
    assert again["already"] and len(env.EMAIL.sent) == 4


def test_rate_limit_leaves_pending(client, env):
    setup_content(env)
    env.EMAIL.fail_with = "E_DAILY_LIMIT_EXCEEDED"
    r = client.post("/app/api/newsletter/send", json={"kind": "note", "ids": 1}).json()
    assert r["sent_count"] == 0 and r["pending"] == 4
    env.EMAIL.fail_with = None
    asyncio.run(newsletter.run_scheduled(env)); asyncio.run(newsletter.run_scheduled(env))
    camp = client.get("/app/api/newsletter/campaigns").json()[0]
    assert camp["status"] == "sent" and camp["sent_count"] == 4


def test_unsubscribed_mid_campaign_is_skipped(client, env):
    setup_content(env)
    client.post("/app/api/newsletter/send", json={"kind": "post", "ids": 1})
    env.cms.conn.execute("UPDATE subscriber SET status='unsubscribed' WHERE email='s3@example.com'")
    env.cms.conn.commit()
    asyncio.run(newsletter.run_scheduled(env))
    camp = client.get("/app/api/newsletter/campaigns").json()[0]
    assert camp["status"] == "sent" and camp["sent_count"] == 3


def test_test_send(client, env):
    setup_content(env)
    r = client.post("/app/api/newsletter/send", json={"kind": "post", "ids": 1, "test_to": "yo@example.com"}).json()
    assert r["test"] and env.EMAIL.sent[0]["subject"].startswith("[prueba]")
    assert client.get("/app/api/newsletter/campaigns").json() == []


def test_cron_purga_lo_vencido(env):
    import asyncio
    import newsletter

    c = env.cms.conn
    c.executescript("""
        INSERT INTO subscriber (email, token, status, created_at) VALUES
          ('viejo@example.com', 't1', 'pending', '2020-01-01T00:00:00Z'),
          ('fresco@example.com', 't2', 'pending', strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
          ('activo@example.com', 't3', 'active', '2020-01-01T00:00:00Z');
        INSERT INTO newsletter_confirm_log (subscriber_id, sent_at) VALUES
          (1, '2020-01-01T00:00:00Z'), (2, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));
    """)
    asyncio.run(newsletter.run_scheduled(env))
    assert [r[0] for r in c.execute("SELECT email FROM subscriber ORDER BY id")] == [
        "fresco@example.com", "activo@example.com"]
    assert c.execute("SELECT COUNT(*) FROM newsletter_confirm_log").fetchone()[0] == 1


def test_cron_sigue_mandando_si_falla_la_purga(env):
    import asyncio
    import newsletter

    env.cms.conn.execute("DROP TABLE newsletter_confirm_log")  # tabla nueva aun sin aplicar en la D1
    asyncio.run(newsletter.run_scheduled(env))  # no debe lanzar
