"""Textos fijos del sitio editables desde la app (/app/api/pagina)."""


def test_pagina_empty_before_table_exists(client):
    assert client.get("/app/api/pagina").json() == {}


def test_pagina_requires_access_header(anon):
    assert anon.get("/app/api/pagina").status_code == 401
    assert anon.put("/app/api/pagina/perfil", json={"nombre": "x"}).status_code == 401


def test_save_perfil_creates_table_and_trims(client):
    r = client.put("/app/api/pagina/perfil", json={
        "nombre": "  Javier  ", "alias": "@serchi", "descripcion": "Hago **cosas**.", "extra": "fuera"})
    assert r.status_code == 200
    body = r.json()
    assert body["nombre"] == "Javier" and body["descripcion"] == "Hago **cosas**."
    assert "extra" not in body and body["updated_at"]
    assert client.get("/app/api/pagina").json()["perfil"]["alias"] == "@serchi"


def test_save_again_replaces_block(client):
    client.put("/app/api/pagina/me_gusta", json={"texto": "uno"})
    client.put("/app/api/pagina/me_gusta", json={"texto": "dos"})
    assert client.get("/app/api/pagina").json()["me_gusta"]["texto"] == "dos"


def test_unknown_block_is_404(client):
    assert client.put("/app/api/pagina/footer", json={}).status_code == 404


def test_links_drop_empty_rows_and_reject_non_http(client):
    ok = client.put("/app/api/pagina/sitios", json={"items": [
        {"texto": "Blog de Ana", "url": "https://ana.cl"},
        {"texto": "", "url": ""},
        {"url": "https://solo-url.cl"},
    ]})
    assert ok.status_code == 200
    assert ok.json()["items"] == [
        {"texto": "Blog de Ana", "url": "https://ana.cl"},
        {"texto": "https://solo-url.cl", "url": "https://solo-url.cl"},
    ]
    bad = client.put("/app/api/pagina/otras_paginas", json={"items": [{"texto": "x", "url": "javascript:alert(1)"}]})
    assert bad.status_code == 400


def test_ahora_sections_need_title_and_text(client):
    r = client.put("/app/api/pagina/ahora", json={"bajada": "En qué estoy.", "secciones": [
        {"titulo": "TRABAJO", "texto": "En Aguas Transparentes."},
        {"titulo": "", "texto": ""},
    ]})
    assert r.status_code == 200 and len(r.json()["secciones"]) == 1
    bad = client.put("/app/api/pagina/ahora", json={"secciones": [{"titulo": "LEYENDO", "texto": " "}]})
    assert bad.status_code == 400


def test_fijado_visible_is_boolean(client):
    r = client.put("/app/api/pagina/fijado", json={"visible": 0, "titulo": "Hola", "texto": "uno\n\ndos"})
    assert r.json()["visible"] is False
