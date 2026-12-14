def add(env, name, status="pending"):
    env.cms.conn.execute(
        "INSERT INTO guestbook_entry (name, message, status) VALUES (?, 'hola', ?)", (name, status))
    env.cms.conn.commit()
    return env.cms.conn.execute("SELECT MAX(id) FROM guestbook_entry").fetchone()[0]


def test_list_and_counts(client, env):
    add(env, "A"); add(env, "B"); add(env, "C", "approved")
    body = client.get("/app/api/guestbook?status=pending").json()
    assert [i["name"] for i in body["items"]] == ["B", "A"]
    assert body["counts"] == {"pending": 2, "approved": 1}
    assert client.get("/app/api/guestbook?status=x").status_code == 400


def test_approve_and_reply_in_one_call(client, env):
    i = add(env, "A")
    r = client.patch(f"/app/api/guestbook/{i}", json={"status": "approved", "reply": "¡gracias!"}).json()
    assert r["status"] == "approved" and r["reply"] == "¡gracias!" and r["approved_at"] and r["replied_at"]
    r = client.patch(f"/app/api/guestbook/{i}", json={"reply": ""}).json()
    assert r["reply"] is None


def test_delete(client, env):
    i = add(env, "A")
    assert client.delete(f"/app/api/guestbook/{i}").json()["ok"]
    assert client.delete(f"/app/api/guestbook/{i}").status_code == 404
