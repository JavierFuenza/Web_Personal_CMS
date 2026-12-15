"""Pruebas de seguridad del CMS (cms.javierfuenzam.com, detras de Cloudflare Access).

Los identificadores (CMS-01, ...) son los de docs/seguridad.md, donde estan el
detalle de cada hallazgo y como arreglarlo.

Las pruebas marcadas con `pendiente(...)` describen el comportamiento seguro que
TODAVIA NO existe: hoy fallan a proposito (xfail estricto). Cuando se arregla el
hallazgo, la prueba pasa, pytest la informa como XPASS y la corrida falla: en ese
momento se borra el marcador `pendiente`. La meta es cero xfail.

Las pruebas sin marcador protegen defensas que ya existen (regresiones).

    uv run --with fastapi --with jinja2 --with python-multipart --with httpx --with pytest pytest tests
"""

import base64
import hashlib
import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from conftest import ACCESS_AUD, ACCESS_TEAM_DOMAIN, ROOT, b64url, firmar_jwt

OTRO = "https://evil.example"
PROPIO = "http://testserver"  # origen de TestClient


def pendiente(ident, motivo):
    return pytest.mark.xfail(strict=True, reason=f"{ident} (docs/seguridad.md): {motivo}")


class FakeBucket:
    def __init__(self):
        self.deleted = []

    async def delete(self, key):
        self.deleted.append(key)


def _app(env):
    import main

    async def app(scope, receive, send):
        scope["env"] = env
        await main.app(scope, receive, send)

    return app


def cliente(env, token="valido", **headers):
    """TestClient que no relanza excepciones. token: "valido", None (sin cabecera) o un JWT."""
    if token == "valido":
        token = firmar_jwt()
    if token is not None:
        headers["Cf-Access-Jwt-Assertion"] = token
    return TestClient(_app(env), headers=headers, raise_server_exceptions=False, follow_redirects=False)


@pytest.fixture
def datos(env):
    env.R2_ACCOUNT_ID = "cuenta"
    env.R2_ACCESS_KEY_ID = "AKID-PRUEBA"
    env.R2_SECRET_ACCESS_KEY = "secreto-de-prueba"
    env.R2_BUCKET = "cms-media"
    env.cms_media = FakeBucket()
    c = env.cms.conn
    c.execute("INSERT INTO entry (type, title, slug, status, body, published_at) "
              "VALUES ('post', 'Escrito', 'escrito', 'published', 'hola', '2026-01-01T00:00:00')")
    c.execute("INSERT INTO note (body, status, file_path) VALUES ('nota', 'published', 'nota.jpg')")
    c.execute("INSERT INTO guestbook_entry (name, message) VALUES ('Ana', 'hola')")
    c.execute("INSERT INTO subscriber (email, token, status) VALUES ('s@example.com', 'tok', 'active')")
    c.commit()
    return env


def _cuenta(env, tabla):
    return env.cms.conn.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0]


# --- CMS-01: toda ruta del Worker exige Access ----------------------------------------------

def _rutas():
    import main

    out = []
    for r in main.app.routes:
        ruta = re.sub(r"\{[^}]+\}", "1", getattr(r, "path", ""))
        for metodo in sorted(getattr(r, "methods", None) or {"GET"}):
            if metodo != "HEAD":
                out.append((metodo, ruta))
    return out


# Rutas que HOY responden sin Access. Una ruta nueva que no este aqui y responda
# sin Access hace fallar la prueba (no queda tapada por el xfail).
ABIERTAS_HOY = set()


def _param_ruta(metodo, ruta):
    marcas = [pendiente("CMS-01", "la ruta responde sin la sesion de Access")] if (metodo, ruta) in ABIERTAS_HOY else []
    return pytest.param(metodo, ruta, marks=marcas, id=f"{metodo} {ruta}")


@pytest.mark.parametrize("metodo,ruta", [_param_ruta(m, r) for m, r in _rutas()])
def test_toda_ruta_exige_access(datos, metodo, ruta):
    r = cliente(datos, token=None).request(metodo, ruta, json={})
    assert r.status_code in (401, 403, 404, 405), r.status_code


# --- CMS-02: el JWT de Access se valida de verdad ---------------------------------------------

def test_jwt_valido_entra(datos):
    assert cliente(datos).get("/app/api/me").status_code == 200


def _alterado():
    cab, _, firma = firmar_jwt().split(".")
    carga = b64url(json.dumps({"aud": [ACCESS_AUD], "iss": ACCESS_TEAM_DOMAIN, "email": "intruso@example.com",
                               "exp": int(time.time()) + 3600}).encode())
    return f"{cab}.{carga}.{firma}"


def _sin_firma():
    cab = b64url(json.dumps({"alg": "none", "typ": "JWT"}).encode())
    carga = b64url(json.dumps({"aud": [ACCESS_AUD], "iss": ACCESS_TEAM_DOMAIN, "email": "x@example.com",
                               "exp": int(time.time()) + 3600}).encode())
    return f"{cab}.{carga}."


JWT_INVALIDOS = {
    "basura": lambda: "basura",
    "firma-alterada": _alterado,
    "alg-none": _sin_firma,
    "vencido": lambda: firmar_jwt({"exp": int(time.time()) - 60, "iat": int(time.time()) - 3700}),
    "aun-no-valido": lambda: firmar_jwt({"nbf": int(time.time()) + 3600}),
    "otra-audiencia": lambda: firmar_jwt({"aud": ["aud-de-otra-aplicacion"]}),
    "otro-emisor": lambda: firmar_jwt({"iss": "https://otro-equipo.cloudflareaccess.com"}),
    "kid-desconocido": lambda: firmar_jwt(kid="otra-clave"),
}


@pytest.mark.parametrize("caso", list(JWT_INVALIDOS))
def test_jwt_invalido_no_entra(datos, caso):
    r = cliente(datos, token=JWT_INVALIDOS[caso]()).get("/app/api/me")
    assert r.status_code in (401, 403)


def test_sin_configuracion_de_access_no_entra_nadie(datos):
    del datos.ACCESS_AUD
    r = cliente(datos).get("/app/api/me")
    assert r.status_code in (401, 403, 500, 503)


def test_app_dev_solo_en_localhost(datos):
    datos.APP_DEV = "1"
    r = cliente(datos, token=None, host="cms.javierfuenzam.com").get("/app/api/me")
    assert r.status_code in (401, 403)
    local = cliente(datos, token=None, host="localhost:8787").get("/app/api/me")
    assert local.status_code == 200


def test_el_usuario_sale_del_jwt(datos):
    r = cliente(datos, **{"Cf-Access-Authenticated-User-Email": "otro@example.com"}).get("/app/api/me")
    assert r.json()["email"] == "javier@example.com"


# --- CMS-03: CSRF --------------------------------------------------------------------------------

ESCRITURAS = [
    ("POST", "/app/api/notes", {"body": "csrf"}),
    ("POST", "/app/api/posts", {"title": "csrf", "body": "x", "status": "draft"}),
    ("POST", "/app/api/photos", {"files": [{"key": "csrf.jpg", "name": "csrf.jpg"}]}),
    ("POST", "/app/api/videos", {"file": {"key": "csrf.mp4", "name": "csrf.mp4"}}),
    ("POST", "/app/api/entries/bulk", {"action": "draft", "entries": [1]}),
    ("POST", "/entries/bulk", {"action": "draft", "ids": [1]}),
    ("POST", "/upload-url", {"filename": "foto.jpg", "content_type": "image/jpeg"}),
    ("POST", "/app/api/newsletter/send", {"kind": "post", "ids": 1}),
    ("PUT", "/app/api/pagina/perfil", {"nombre": "csrf"}),
    ("PUT", "/app/api/notes/1", {"body": "csrf"}),
    ("PATCH", "/app/api/guestbook/1", {"status": "approved"}),
    ("DELETE", "/app/api/notes/1", None),
]
# Con JSON en text/plain el navegador no pide preflight: es un "simple request".


def _params_text_plain():
    for metodo, ruta, cuerpo in ESCRITURAS:
        if metodo != "POST":
            continue  # PUT/PATCH/DELETE siempre llevan preflight
        yield pytest.param(metodo, ruta, cuerpo, id=f"{metodo} {ruta}")


@pytest.mark.parametrize("metodo,ruta,cuerpo", list(_params_text_plain()))
def test_json_en_text_plain_se_rechaza(datos, metodo, ruta, cuerpo):
    r = cliente(datos).request(metodo, ruta, content=json.dumps(cuerpo), headers={"content-type": "text/plain"})
    assert r.status_code in (400, 403, 415, 422)


@pytest.mark.parametrize("metodo,ruta,cuerpo", ESCRITURAS, ids=[f"{m} {r}" for m, r, _ in ESCRITURAS])
def test_escritura_desde_otro_origen_se_rechaza(datos, metodo, ruta, cuerpo):
    r = cliente(datos, origin=OTRO).request(metodo, ruta, json=cuerpo)
    assert r.status_code == 403


@pytest.mark.parametrize("sitio", ["cross-site", "same-site"])
def test_escritura_con_sec_fetch_site_ajeno_se_rechaza(datos, sitio):
    r = cliente(datos, **{"sec-fetch-site": sitio}).post("/app/api/notes", json={"body": "csrf"})
    assert r.status_code == 403
    assert _cuenta(datos, "note") == 1


@pytest.mark.parametrize("metodo,ruta,cuerpo", ESCRITURAS, ids=[f"{m} {r}" for m, r, _ in ESCRITURAS])
def test_escritura_del_mismo_origen_funciona(datos, metodo, ruta, cuerpo):
    r = cliente(datos, origin=PROPIO, **{"sec-fetch-site": "same-origin"}).request(metodo, ruta, json=cuerpo)
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("origen", [OTRO, "null"])
def test_formulario_del_panel_desde_otro_origen(datos, origen):
    antes = _cuenta(datos, "entry")
    r = cliente(datos, origin=origen).post("/form", data={"type": "post", "title": "csrf", "body": "x"})
    assert r.status_code == 403
    assert _cuenta(datos, "entry") == antes


# --- CMS-04: subidas a R2 ---------------------------------------------------------------------

def _firmar_subida(env, filename, content_type):
    return cliente(env).post("/upload-url", json={"filename": filename, "content_type": content_type})


@pytest.mark.parametrize("filename,content_type", [
    ("evil.html", "text/html"), ("evil.htm", "text/html"), ("x.svg", "image/svg+xml"),
    ("x.xhtml", "application/xhtml+xml"), ("x.js", "text/javascript"), ("foto.jpg.html", "text/html"),
    ("foto", "application/octet-stream"), ("foto.jpg", "text/html"), ("foto.jpg", "image/svg+xml"),
])
def test_subida_rechaza_tipos_peligrosos(datos, filename, content_type):
    assert _firmar_subida(datos, filename, content_type).status_code == 400


@pytest.mark.parametrize("filename,content_type", [
    ("IMG_0001.HEIC", "image/heic"), ("a.jpeg", "image/jpeg"), ("a.JPG", "image/jpeg"), ("a.png", "image/png"),
    ("a.webp", "image/webp"), ("a.gif", "image/gif"), ("a.avif", "image/avif"),
    ("v.mp4", "video/mp4"), ("v.mov", "video/quicktime"), ("v.webm", "video/webm"),
])
def test_subida_acepta_fotos_y_videos(datos, filename, content_type):
    r = _firmar_subida(datos, filename, content_type)
    assert r.status_code == 200
    assert r.json()["key"].lower().endswith(filename.rsplit(".", 1)[1].lower())


def test_url_firmada_fija_el_content_type(datos):
    r = _firmar_subida(datos, "foto.jpg", "image/jpeg").json()
    q = parse_qs(urlparse(r["url"]).query)
    assert "content-type" in q["X-Amz-SignedHeaders"][0].split(";")
    assert r.get("content_type") == "image/jpeg"


def test_url_firmada_vence_pronto(datos):
    r = _firmar_subida(datos, "foto.jpg", "image/jpeg").json()
    q = parse_qs(urlparse(r["url"]).query)
    assert int(q["X-Amz-Expires"][0]) <= 900
    assert "secreto-de-prueba" not in r["url"]


# --- CMS-05: keys de R2 que manda el cliente ----------------------------------------------------

KEYS_MALAS = ["../otra.jpg", "carpeta/ajena.jpg", "x.jpg\n", "%2e%2e/x.jpg", "a" * 400 + ".jpg"]


@pytest.mark.parametrize("key", KEYS_MALAS)
@pytest.mark.parametrize("ruta,cuerpo", [
    ("/app/api/notes", lambda k: {"body": "n", "file": {"key": k}}),
    ("/app/api/photos", lambda k: {"files": [{"key": k, "name": "x.jpg"}]}),
    ("/app/api/videos", lambda k: {"file": {"key": k, "name": "x.mp4"}}),
], ids=["notas", "fotos", "videos"])
def test_key_de_r2_con_formato_seguro(datos, ruta, cuerpo, key):
    r = cliente(datos).post(ruta, json=cuerpo(key))
    assert r.status_code == 400


def test_no_borra_archivo_que_otra_publicacion_usa(datos):
    c = cliente(datos)
    a = c.post("/app/api/notes", json={"body": "a", "file": {"key": "compartida.jpg"}}).json()["id"]
    c.post("/app/api/notes", json={"body": "b", "file": {"key": "compartida.jpg"}})
    assert c.delete(f"/app/api/notes/{a}").status_code == 200
    assert "compartida.jpg" not in datos.cms_media.deleted


def test_un_lote_con_una_key_mala_no_crea_nada(datos):
    antes = _cuenta(datos, "entry")
    r = cliente(datos).post("/app/api/photos", json={"files": [
        {"key": "buena.jpg", "name": "a.jpg"}, {"key": "../mala.jpg", "name": "b.jpg"}]})
    assert r.status_code == 400
    assert _cuenta(datos, "entry") == antes


def test_panel_antiguo_tambien_valida_las_keys(datos):
    antes = _cuenta(datos, "entry")
    r = cliente(datos).post("/form", data={"type": "photo", "title": "x", "file_keys": ["../otra.jpg"]})
    assert r.status_code == 303 and "Error" in r.headers["location"]
    assert _cuenta(datos, "entry") == antes


def test_borrar_en_el_panel_antiguo_respeta_archivos_compartidos(datos):
    c = datos.cms.conn
    c.execute("INSERT INTO entry (type, title, slug, status, file_path) VALUES ('photo', 'a', 'a', 'published', 'comun.jpg')")
    c.execute("INSERT INTO entry (type, title, slug, status, file_path) VALUES ('photo', 'b', 'b', 'published', 'comun.jpg')")
    c.commit()
    ids = [r[0] for r in c.execute("SELECT id FROM entry WHERE file_path = 'comun.jpg'")]
    assert cliente(datos).post("/entries/bulk", json={"action": "delete", "ids": ids[:1]}).status_code == 200
    assert "comun.jpg" not in datos.cms_media.deleted  # la otra entry todavia lo usa
    assert cliente(datos).post("/entries/bulk", json={"action": "delete", "ids": ids[1:]}).status_code == 200
    assert datos.cms_media.deleted == ["comun.jpg"]  # ya huerfano


@pytest.mark.parametrize("nombre", ["x" * 400 + ".jpg", "foto.jpg", "a b ñ.png", "y" * 300])
def test_las_keys_que_emite_el_servidor_son_validas(nombre):
    import uploads

    key = uploads.make_key(nombre)
    assert uploads.key_valida(key), key
    if "." in nombre and nombre.rsplit(".", 1)[1] in uploads.TIPOS:
        assert key.endswith("." + nombre.rsplit(".", 1)[1])


# --- CMS-06: cabeceras de seguridad -----------------------------------------------------------

@pytest.mark.parametrize("ruta", ["/panel", "/form", "/editar/1"])
def test_paginas_del_panel_con_cabeceras(datos, ruta):
    h = cliente(datos).get(ruta).headers
    assert "frame-ancestors 'none'" in h.get("content-security-policy", "")
    assert h.get("x-frame-options") == "DENY"
    assert h.get("x-content-type-options") == "nosniff"
    assert h.get("referrer-policy") in ("no-referrer", "same-origin", "strict-origin-when-cross-origin")


@pytest.mark.parametrize("ruta", ["/app/api/me", "/app/api/feed", "/app/api/guestbook",
                                  "/app/api/newsletter/subscribers"])
def test_api_privada_no_se_cachea(datos, ruta):
    h = cliente(datos).get(ruta).headers
    assert "no-store" in h.get("cache-control", "")
    assert h.get("x-content-type-options") == "nosniff"


def _reglas_headers():
    """Parsea public/_headers (formato de Workers Static Assets / Pages)."""
    archivo = ROOT / "public" / "_headers"
    assert archivo.exists(), "falta public/_headers"
    reglas, actual = {}, None
    for linea in archivo.read_text().splitlines():
        if not linea.strip() or linea.lstrip().startswith("#"):
            continue
        if not linea[0].isspace():
            actual = linea.strip()
            reglas[actual] = {}
        elif actual and ":" in linea:
            k, v = linea.strip().split(":", 1)
            reglas[actual][k.strip().lower()] = v.strip()
    return reglas


def test_estaticos_con_cabeceras(datos):
    reglas = _reglas_headers()
    for patron in ("/app/*", "/static/*"):
        assert patron in reglas or "/*" in reglas, patron
        r = {**reglas.get("/*", {}), **reglas.get(patron, {})}
        assert "frame-ancestors 'none'" in r.get("content-security-policy", "")
        assert r.get("x-content-type-options") == "nosniff"
    # La CSP de /app/ debe permitir el script en linea del tema por su hash, no con 'unsafe-inline'.
    html = (ROOT / "public" / "app" / "index.html").read_text()
    csp = {**reglas.get("/*", {}), **reglas.get("/app/*", {})}["content-security-policy"]
    for script in re.findall(r"<script>(.*?)</script>", html, re.S):
        h = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        assert f"'sha256-{h}'" in csp
    assert "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0]


# --- CMS-07 / CMS-08 -------------------------------------------------------------------------

@pendiente("CMS-07", "GET /init modifica la base (debe ser POST o no existir)")
def test_init_no_es_get(datos):
    assert cliente(datos).get("/init").status_code in (404, 405)


@pendiente("CMS-08", "el asunto del newsletter puede llevar saltos de linea")
@pytest.mark.parametrize("campo", ["titulo", "asunto"])
def test_asunto_sin_saltos_de_linea(datos, campo):
    if campo == "titulo":
        datos.cms.conn.execute("UPDATE entry SET title = 'Hola\r\nBcc: x@example.com' WHERE id = 1")
        datos.cms.conn.commit()
        cuerpo = {"kind": "post", "ids": 1}
    else:
        cuerpo = {"kind": "post", "ids": 1, "subject": "Hola\r\nBcc: x@example.com"}
    asunto = cliente(datos).post("/app/api/newsletter/preview", json=cuerpo).json()["subject"]
    assert "\r" not in asunto and "\n" not in asunto


# --- Defensas que ya existen (regresiones) ------------------------------------------------------

XSS = '"><script>alert(1)</script><img src=x onerror=alert(1)>'


def test_panel_escapa_titulos_y_mensaje(datos):
    datos.cms.conn.execute("UPDATE entry SET title = ?, description = ? WHERE id = 1", (XSS, XSS))
    datos.cms.conn.commit()
    html = cliente(datos).get("/panel", params={"msg": XSS}).text
    assert "<script>alert(1)" not in html and "<img src=x" not in html


def test_formulario_de_edicion_escapa_valores(datos):
    datos.cms.conn.execute("UPDATE entry SET title = ?, body = ?, slug = ? WHERE id = 1",
                           (XSS, "</textarea><script>alert(1)</script>", XSS))
    datos.cms.conn.commit()
    html = cliente(datos).get("/editar/1").text
    assert "<script>alert(1)" not in html and "<img src=x" not in html


def test_correo_del_newsletter_escapa_contenido(datos):
    datos.cms.conn.execute("UPDATE entry SET title = ?, body = ? WHERE id = 1", (XSS, XSS))
    datos.cms.conn.commit()
    r = cliente(datos).post("/app/api/newsletter/preview", json={"kind": "post", "ids": 1, "intro": XSS}).json()
    assert "<script>alert(1)" not in r["html"] and "<img src=x" not in r["html"]


@pytest.mark.parametrize("url", ["javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,<script>",
                                 "vbscript:x", "//evil.example", "ftp://x.cl"])
def test_enlaces_de_la_pagina_solo_http(datos, url):
    r = cliente(datos).put("/app/api/pagina/sitios", json={"items": [{"texto": "x", "url": url}]})
    assert r.status_code == 400


@pytest.mark.parametrize("estado", ["' OR 1=1 --", "active' OR '1'='1"])
def test_suscriptores_no_inyecta_sql(datos, estado):
    r = cliente(datos).get("/app/api/newsletter/subscribers", params={"status": estado})
    assert r.status_code == 200 and r.json() == []


def test_moderacion_valida_estado(datos):
    r = cliente(datos).patch("/app/api/guestbook/1", json={"status": "publicado'; DROP TABLE x; --"})
    assert r.status_code == 400


def test_feed_valida_estado(datos):
    assert cliente(datos).get("/app/api/feed", params={"status": "' OR 1=1 --"}).status_code == 400


@pytest.mark.parametrize("archivo", ["public/app/app.js", "public/static/panel.js", "public/static/form.js",
                                     "public/static/cms-editor.js"])
def test_js_del_cms_no_usa_sinks_de_html(archivo):
    """Los datos (incluido el libro de visitas, que escribe cualquiera) se pintan con
    textContent / createElement, nunca como HTML."""
    js = (ROOT / archivo).read_text()
    for sink in (r"\.innerHTML\b", r"\.outerHTML\b", r"insertAdjacentHTML\s*\(", r"document\.write",
                 r"\beval\s*\(", r"new\s+Function\s*\("):
        assert not re.search(sink, js), f"{archivo} usa {sink}"


def test_wrangler_cierra_las_urls_sin_access():
    import tomllib

    conf = tomllib.loads((ROOT / "wrangler.toml").read_text())
    assert conf.get("workers_dev") is False
    assert conf.get("preview_urls") is False
    for nombre in conf.get("vars", {}):
        assert not any(p in nombre.upper() for p in ("TOKEN", "SECRET", "PASSWORD", "SALT")), nombre
        assert nombre.upper() != "R2_ACCESS_KEY_ID"


def test_service_worker_no_cachea_datos():
    sw = (ROOT / "public" / "app" / "sw.js").read_text()
    assert "e.request.method !== 'GET'" in sw
    assert "startsWith('/app/api/')" in sw
