# Seguridad de javierfuenzam.com: hallazgos, pruebas y cómo arreglarlos

Revisión de seguridad de diciembre de 2026. Este archivo es **idéntico en los cuatro
repos** del sitio y está escrito para que una sesión de programación **sin contexto
previo** pueda arreglar todo lo que se encontró. Si cambias algo aquí, copia el archivo
a los otros tres repos.

| Repo | Qué es | Dónde corre |
|---|---|---|
| `Web-Personal` | Sitio estático (HTML/CSS/JS en `src/`, sin build) | Cloudflare Pages, `javierfuenzam.com` |
| `Api-Web-Personal` | API pública (Python Worker con FastAPI), Worker `api-web-personal` | `api.javierfuenzam.com` |
| `Web_Personal_CMS` | CMS: panel antiguo (Jinja), app `/app/` (PWA), `/app/api/*`, newsletter y cron. Worker `web-personal-cms` | `cms.javierfuenzam.com`, detrás de Cloudflare Access |
| `Blog-Web-Personal` | Blog renderizado en el servidor (FastAPI, mistune, Jinja) | `blog.javierfuenzam.com` |

La API y el CMS comparten la D1 `cms` y el bucket R2 `cms-media`, que se publica en
`media.javierfuenzam.com`. Todos los hosts son subdominios de `javierfuenzam.com`, o sea
**el mismo sitio** para el navegador (esto importa en CMS-03 y CMS-04).

---

## 0. Cómo usar este documento

### Correr las pruebas

| Repo | Archivo de pruebas de seguridad | Comando (desde la raíz del repo) |
|---|---|---|
| `Api-Web-Personal` | `tests/test_seguridad.py` | `uv run --with fastapi --with httpx --with pytest pytest tests` |
| `Web_Personal_CMS` | `tests/test_seguridad.py` (+ `tests/conftest.py`) | `uv run --with fastapi --with jinja2 --with python-multipart --with httpx --with pytest pytest tests` |
| `Blog-Web-Personal` | `tests/test_seguridad.py` | `uv run pytest` |
| `Web-Personal` | `tests/seguridad.test.mjs` | `cd tests && npm install && npx playwright install chromium && npm test` |

Estado al escribir esto (antes de la corrección, todas las corridas en verde):

| Repo | Pasan | Pendientes (hallazgos abiertos) |
|---|---|---|
| API | 124 | 36 xfail |
| CMS | 91 | 83 xfail |
| Blog | 52 | 14 xfail |
| Sitio | 20 | 4 todo |

Estado después de la corrección (sección 9): **cero pendientes en las cuatro suites**.

| Repo | Pasan | Pendientes |
|---|---|---|
| API | 164 | 0 |
| CMS | 179 | 0 |
| Blog | 76 | 0 |
| Sitio | 24 | 0 |

### Cómo funcionan las pruebas "pendientes"

Cada hallazgo tiene un identificador (`CMS-01`, `API-06`, …). Las pruebas de un
hallazgo abierto describen el comportamiento **seguro** que todavía no existe, y están
marcadas para que hoy fallen sin romper la corrida:

- **Python** (`pytest`): decorador `@pendiente("ID", "motivo")`, que es
  `pytest.mark.xfail(strict=True, ...)`. Cuando arreglas el hallazgo, la prueba pasa,
  pytest la informa como `XPASS(strict)` y **la corrida falla a propósito**. Eso te
  avisa que ya puedes **borrar el decorador `@pendiente(...)`** de esa prueba.
  - Excepción, CMS-01: en `Web_Personal_CMS/tests/test_seguridad.py` las rutas abiertas
    están en el conjunto `ABIERTAS_HOY`. Cuando todas exijan Access, déjalo como
    `ABIERTAS_HOY = set()`.
- **Node** (`node:test`, sitio): helper `pendiente(ident, nombre, fn)`. Si la prueba
  falla queda como `todo`; si pasa, falla con «parece arreglado: cambia pendiente(...)
  por test(...)». Entonces cambias `pendiente('WEB-01', ...)` por `test(...)`.
- Para ver por qué falla hoy una prueba pendiente:
  `pytest tests/test_seguridad.py --runxfail -k nombre_de_la_prueba`.

### Reglas para la sesión que arregla

1. **La meta es cero xfail y cero todo** en las cuatro suites, sin debilitar ninguna
   aserción. Si una prueba te parece mal planteada, explícalo en el PR en vez de
   aflojarla.
2. Las pruebas son el contrato. El código de este documento es una guía: el de CMS-01,
   CMS-02 y CMS-03 ya se probó contra las pruebas (en una copia del repo); el resto es
   orientativo.
3. Un commit por hallazgo (`CMS-02: validar el JWT de Access`, etc.), en la rama de
   trabajo del repo. Las suites que ya pasaban (`test_entries.py`, `test_publico.py`,
   etc.) tienen que seguir pasando.
4. Lo que **no se puede probar aquí** (configuración de Cloudflare, secretos, cambios
   en la D1 remota) va en una sección **«Antes de desplegar»** de la descripción del
   PR, con los comandos exactos.
5. `Api-Web-Personal/sql/guestbook_newsletter.sql` tiene una copia en
   `Web_Personal_CMS/tests/guestbook_newsletter.sql`. Si cambias el esquema (API-09),
   cambia los dos. `mailer.py` también existe en los dos repos: mantenlos iguales.
6. Este documento no se borra al terminar. Marca cada hallazgo como arreglado en la
   tabla de la sección 1 (columna «Estado»).

---

## 1. Resumen

| ID | Gravedad | Repo | Hallazgo | Estado |
|---|---|---|---|---|
| CMS-01 | **Alta** | CMS | Las rutas del panel antiguo y `/docs` no exigen Access en el Worker | arreglado |
| CMS-02 | **Alta** | CMS | El JWT de Access no se valida: basta con mandar la cabecera | arreglado |
| CMS-03 | **Alta** | CMS | CSRF: cualquier sitio puede escribir en el CMS con la sesión de Access | arreglado |
| CMS-04 | Media | CMS | `/upload-url` firma subidas de cualquier tipo (HTML/SVG en `media.`) | arreglado |
| CMS-06 | Media | CMS | Sin CSP, `X-Frame-Options`, `nosniff` ni `no-store` | arreglado |
| WEB-01 | Media | Sitio | Sin cabeceras de seguridad (`src/_headers`) | arreglado |
| API-06 | Media | API | Cualquier sitio puede firmar o suscribir desde el navegador de sus visitas | arreglado |
| API-09 | Media | API | Sin tope de correos de confirmación por destinatario | arreglado |
| API-03 | Media | API | `GET` del enlace confirma la suscripción (lo abren los antivirus) | arreglado |
| API-05 | Media | API | El hash de IP usa una sal pública si falta `IP_SALT` | arreglado |
| API-01 | Media | API | `limit` sin tope: `-1` o `100000` devuelven toda la tabla | arreglado |
| API-12 | Baja | API | Enteros enormes en la URL responden 500 | arreglado |
| API-02 | Baja | API | Sin tope de etiquetas (D1 admite 100 parámetros) | arreglado |
| API-10 | Baja | API | Sin tope de tamaño del cuerpo | arreglado |
| API-07 | Baja | API | El sitio web de una firma acepta comillas, `<>`, `usuario@`, control | arreglado |
| API-11 | Baja | API | El enlace de confirmación no vence | arreglado |
| API-04 | Baja | API | Sin cabeceras de seguridad en páginas HTML y JSON | arreglado |
| API-08 | Baja | API | `/docs`, `/redoc` y `/openapi.json` públicos | arreglado |
| CMS-05 | Baja | CMS | Las keys de R2 vienen del cliente; borrar puede borrar archivos ajenos | arreglado |
| CMS-07 | Baja | CMS | `GET /init` modifica la base | arreglado |
| CMS-08 | Baja | CMS | El asunto del newsletter admite saltos de línea | arreglado |
| BLOG-01 | Baja | Blog | El slug se pega sin validar en la URL de la API | arreglado |
| BLOG-02 | Baja | Blog | Sin cabeceras de seguridad | arreglado |
| BLOG-03 | Baja | Blog | `mistune` sin versión mínima ni lockfile | arreglado |
| BLOG-04 | Baja | Blog | `/docs`, `/redoc` y `/openapi.json` públicos | arreglado |

**Orden sugerido:** CMS-01 → CMS-02 → CMS-03 → CMS-04 → CMS-06 → WEB-01 → API-06 →
API-09 → API-03 → API-05 → API-01/API-12/API-02/API-10 → el resto.

Antes de la corrección, la única barrera real del CMS era la configuración de Cloudflare
Access. CMS-01, CMS-02 y CMS-03 juntos significaban que **un error de configuración en
Access, o una página maliciosa que visites con la sesión abierta, bastaba para escribir
o borrar contenido**. Por eso iban primero.

---

## 2. CMS (`Web_Personal_CMS`)

### CMS-01 — Rutas sin control de acceso en el Worker (Alta)

**Dónde.** `src/main.py`: `GET /init`, `GET /panel`, `GET|POST /form`,
`POST /upload-url`, `POST /entries/bulk`, `GET|POST /editar/{entry_id}`, y además
`/docs`, `/redoc`, `/openapi.json` y `/docs/oauth2-redirect` (FastAPI los publica por
defecto). Solo los routers de `/app/api/*` (`app_api.py`, `guestbook_admin.py`,
`newsletter.py`) tienen `Depends(require_access)`.

**Qué pasa.** El Worker confía en que Access esté delante de **todo** el host. Si la
aplicación de Access cubre solo una ruta (por ejemplo `/app`), si alguien cambia o
borra la política, o si el Worker queda alcanzable por otro hostname (un dominio
nuevo, `workers_dev` reactivado), el panel queda abierto a internet: crear, editar y
borrar publicaciones, firmar subidas a R2 y ver el esquema completo en `/docs`.
Comprobado: sin cabecera, `/panel`, `/form`, `/upload-url` y `/editar/1` responden 200.

**Arreglo** (probado). Dependencia global en la app y documentación apagada:

```python
# src/main.py
from fastapi import Depends, FastAPI, Form, Request
from access import require_access

app = FastAPI(dependencies=[Depends(require_access)],
              docs_url=None, redoc_url=None, openapi_url=None)
```

Los routers pueden conservar su `dependencies=[Depends(require_access)]` (FastAPI
cachea la dependencia dentro de una misma petición). Los estáticos de `public/` los
sirve Workers Assets antes de llegar a FastAPI: no pasan por esta dependencia, pero sí
por Access (ver la verificación).

**Pruebas.** `test_toda_ruta_exige_access` recorre `main.app.routes`, así que cualquier
ruta nueva queda cubierta sola. Al terminar, `ABIERTAS_HOY = set()`.

**Antes de desplegar / verificar.** En Zero Trust › Access › Applications, la
aplicación del CMS debe cubrir `cms.javierfuenzam.com` **con la ruta vacía** (todo el
host). Después: `curl -sI https://cms.javierfuenzam.com/panel` y
`curl -sI https://cms.javierfuenzam.com/static/form.js` deben redirigir al login de
`*.cloudflareaccess.com`, no responder 200.

### CMS-02 — El JWT de Access no se valida (Alta)

**Dónde.** `src/access.py`.

**Qué pasa.** `require_access` solo mira que exista la cabecera
`Cf-Access-Jwt-Assertion`, con cualquier valor, y toma el correo de
`Cf-Access-Authenticated-User-Email`. Las dos cabeceras las puede mandar cualquiera.
Si una petición llega al Worker sin pasar por Access (ver CMS-01), `-H
'Cf-Access-Jwt-Assertion: x'` basta para entrar. Además `APP_DEV = "1"` desactiva la
verificación en **cualquier** host: si esa variable llega a `[vars]` de producción, el
CMS queda abierto. Comprobado: con `Cf-Access-Jwt-Assertion: basura`,
`/app/api/me` responde 200.

**Arreglo** (probado). Validar el JWT: firma RS256 contra las claves públicas del
equipo de Access, `aud` igual al AUD de la aplicación, `iss` igual al dominio del
equipo, `exp` y `nbf` (30 s de margen). Sin configuración, no entra nadie. `APP_DEV`
solo vale en `localhost`/`127.0.0.1`. El correo sale del JWT.

Variables nuevas en `wrangler.toml` (`[vars]`, no son secretos):

```toml
# Cloudflare Access (CMS-02). El AUD está en Zero Trust › Access › Applications ›
# (la app del CMS) › Overview › "Application Audience (AUD) Tag".
ACCESS_TEAM_DOMAIN = "https://<equipo>.cloudflareaccess.com"
ACCESS_AUD = "<AUD tag>"
```

`src/access.py` completo (RS256 en Python puro: no agrega dependencias y funciona igual
en Pyodide y en CPython):

```python
"""Control de acceso del CMS: valida el JWT que Cloudflare Access agrega a cada
peticion (Cf-Access-Jwt-Assertion). RS256 en Python puro: sin dependencias,
funciona igual en Pyodide (Workers) y en CPython (pruebas)."""

import base64
import hashlib
import hmac
import json
import time

from fastapi import HTTPException, Request

_DIGESTINFO_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")
_HOSTS_DEV = {"localhost", "127.0.0.1"}
_cache = {"claves": None, "vence": 0.0}


def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _rs256_ok(entrada, firma, jwk):
    n = int.from_bytes(_b64d(jwk["n"]), "big")
    e = int.from_bytes(_b64d(jwk["e"]), "big")
    k = (n.bit_length() + 7) // 8
    if len(firma) != k:
        return False
    em = pow(int.from_bytes(firma, "big"), e, n).to_bytes(k, "big")
    digest = _DIGESTINFO_SHA256 + hashlib.sha256(entrada).digest()
    return hmac.compare_digest(em, b"\x00\x01" + b"\xff" * (k - len(digest) - 3) + b"\x00" + digest)


async def get_jwks(env):
    """Claves publicas de Access, cacheadas 1 h. Las pruebas reemplazan esta funcion."""
    if _cache["claves"] and _cache["vence"] > time.time():
        return _cache["claves"]
    from pyodide.http import pyfetch

    resp = await pyfetch(f"{env.ACCESS_TEAM_DOMAIN.rstrip('/')}/cdn-cgi/access/certs")
    claves = (await resp.json())["keys"]
    _cache.update(claves=claves, vence=time.time() + 3600)
    return claves


async def validar(env, token):
    """Claims del JWT si es valido para esta aplicacion de Access; None si no."""
    equipo = (getattr(env, "ACCESS_TEAM_DOMAIN", None) or "").rstrip("/")
    aud = getattr(env, "ACCESS_AUD", None) or ""
    if not (equipo and aud and token):
        return None
    try:
        cab_b64, carga_b64, firma_b64 = token.split(".")
        cab, carga = json.loads(_b64d(cab_b64)), json.loads(_b64d(carga_b64))
        firma = _b64d(firma_b64)
    except ValueError:
        return None
    if not isinstance(cab, dict) or not isinstance(carga, dict) or cab.get("alg") != "RS256":
        return None
    jwk = next((k for k in await get_jwks(env) if k.get("kid") == cab.get("kid")), None)
    if jwk is None or not _rs256_ok(f"{cab_b64}.{carga_b64}".encode(), firma, jwk):
        return None
    ahora = time.time()
    auds = carga.get("aud") if isinstance(carga.get("aud"), list) else [carga.get("aud")]
    if aud not in auds or carga.get("iss") != equipo:
        return None
    if not isinstance(carga.get("exp"), (int, float)) or carga["exp"] < ahora - 30:
        return None
    if carga.get("nbf", 0) > ahora + 30:
        return None
    return carga


async def require_access(request: Request):
    env = request.scope["env"]
    if getattr(env, "APP_DEV", None) == "1" and request.url.hostname in _HOSTS_DEV:
        return "dev"
    claims = await validar(env, request.headers.get("cf-access-jwt-assertion"))
    if claims is None:
        raise HTTPException(status_code=401, detail="Falta la sesion de Cloudflare Access")
    return claims.get("email") or ""
```

Notas:

- **Contrato con las pruebas:** `tests/conftest.py` reemplaza `access.get_jwks(env)`
  (async) por una clave RSA de prueba y firma JWT con `firmar_jwt(...)`. Mantén ese
  nombre y esa firma.
- `get_jwks` usa `pyodide.http.pyfetch`. Si en el runtime de Workers falla, usa
  `from js import fetch` como `Blog-Web-Personal/src/api_client.py`. Pruébalo con
  `npx wrangler dev` antes de desplegar.
- `_cache` vive mientras viva el isolate: si Access rota sus claves y llega un `kid`
  desconocido, como mejora puedes refrescar la caché una vez antes de rechazar.

**Pruebas.** `test_jwt_valido_entra`, `test_jwt_invalido_no_entra` (basura, firma
alterada, `alg: none`, vencido, aún no válido, otra audiencia, otro emisor, `kid`
desconocido), `test_sin_configuracion_de_access_no_entra_nadie`,
`test_app_dev_solo_en_localhost`, `test_el_usuario_sale_del_jwt`.

**Antes de desplegar.** Agregar `ACCESS_TEAM_DOMAIN` y `ACCESS_AUD` en el **mismo**
despliegue (sin ellas no entra nadie). Confirmar que `APP_DEV` no está en `[vars]` ni
como secreto (`npx wrangler secret list --name web-personal-cms`); solo en `.dev.vars`.

### CMS-03 — CSRF en las escrituras (Alta)

**Dónde.** Todas las rutas que escriben: `POST /form`, `POST /editar/{id}`,
`POST /entries/bulk`, `POST /upload-url` y los `POST/PUT/PATCH/DELETE` de
`/app/api/*`. Las de JSON leen `await request.json()`, que **no revisa el
Content-Type**.

**Qué pasa.** Una página cualquiera puede mandar
`fetch("https://cms.javierfuenzam.com/app/api/entries/bulk", {method: "POST", mode: "no-cors", credentials: "include", body: JSON.stringify({...})})`
(con `Content-Type: text/plain`, el valor por defecto) o auto-enviar un `<form>`. Son
«peticiones simples»: no hay preflight de CORS. Si la cookie de Access
(`CF_Authorization`) viaja, Access deja pasar la petición y el Worker la ejecuta.
SameSite no protege cuando el ataque viene de **otro subdominio de
javierfuenzam.com** (mismo sitio): un HTML subido a `media.javierfuenzam.com` (CMS-04)
o un XSS en el sitio público. Comprobado: JSON con `text/plain` a
`/app/api/entries/bulk`, `/entries/bulk` y `/app/api/notes` responde 200, y un `POST
/form` con otro `Origin` responde 303 y crea la entrada.

**Arreglo** (probado). Middleware en `src/main.py`: las escrituras solo se aceptan
desde el mismo origen, y las rutas JSON exigen `application/json`:

```python
from fastapi.responses import JSONResponse

_METODOS_SEGUROS = {"GET", "HEAD", "OPTIONS"}
_RUTAS_JSON = ("/app/api/", "/entries/bulk", "/upload-url")


@app.middleware("http")
async def contra_csrf(request: Request, call_next):
    """Escrituras solo desde este mismo origen, y JSON solo con application/json."""
    if request.method not in _METODOS_SEGUROS:
        propio = f"{request.url.scheme}://{request.url.netloc}"
        origen = request.headers.get("origin")
        sitio = request.headers.get("sec-fetch-site")
        if (origen is not None and origen != propio) or (sitio is not None and sitio not in ("same-origin", "none")):
            return JSONResponse({"detail": "Origen no permitido"}, status_code=403)
        tipo = request.headers.get("content-type", "").split(";")[0].strip().lower()
        con_cuerpo = request.headers.get("content-length", "0") != "0" or "transfer-encoding" in request.headers
        if request.url.path.startswith(_RUTAS_JSON) and con_cuerpo and tipo != "application/json":
            return JSONResponse({"detail": "Se espera Content-Type: application/json"}, status_code=415)
    return await call_next(request)
```

- Sin `Origin` ni `Sec-Fetch-Site` (curl, scripts) se deja pasar: esas peticiones no
  llevan la cookie del navegador. Los navegadores siempre mandan `Origin` en un POST
  entre orígenes. `Origin: null` (iframes con sandbox, `data:`) se rechaza.
- Comprueba con `npx wrangler dev` y en producción que `request.url.scheme` sea
  `https` detrás de Cloudflare. Si no lo es, compara contra una variable
  `CMS_ORIGIN = "https://cms.javierfuenzam.com"`.
- `newsletter/send` ya rechaza `text/plain` (usa un modelo Pydantic); el middleware lo
  hace uniforme para todas.

**Pruebas.** Lista `ESCRITURAS` (12 rutas): `test_json_en_text_plain_se_rechaza`,
`test_escritura_desde_otro_origen_se_rechaza`,
`test_escritura_con_sec_fetch_site_ajeno_se_rechaza`,
`test_formulario_del_panel_desde_otro_origen`. `test_escritura_del_mismo_origen_funciona`
debe seguir pasando.

**Antes de desplegar.** En la aplicación de Access del CMS, configuración de cookies:
**SameSite = Lax** (o Strict si el login sigue funcionando) y **HTTP Only** activado.
Es una segunda capa, no reemplaza al middleware (no protege contra otros subdominios).

### CMS-04 — `/upload-url` firma subidas de cualquier tipo (Media)

**Dónde.** `src/main.py` (`upload_url`) y `src/uploads.py` (`make_key`,
`presign_put`). Clientes: `public/static/form.js` (línea ~124) y `public/app/app.js`
(`putWithProgress`, línea ~167).

**Qué pasa.** La key conserva la extensión que mande el cliente (`.html`, `.svg`,
`.js`…) y la URL firmada solo firma `host`, así que el `PUT` puede llevar cualquier
`Content-Type` (`foto.jpg` con `text/html`). El archivo queda publicado en
`https://media.javierfuenzam.com/...` como una página activa en un subdominio del mismo
sitio: sirve para phishing con tu dominio y como trampolín para CMS-03. Hace falta
sesión en el CMS (o CMS-01/CMS-03), por eso es Media.

**Arreglo.**

1. Lista blanca de extensión → tipos aceptados (en `uploads.py`):

   ```python
   TIPOS = {
       "jpg": {"image/jpeg"}, "jpeg": {"image/jpeg"}, "png": {"image/png"},
       "gif": {"image/gif"}, "webp": {"image/webp"}, "avif": {"image/avif"},
       "heic": {"image/heic", "image/heif"}, "heif": {"image/heif", "image/heic"},
       "mp4": {"video/mp4"}, "mov": {"video/quicktime"}, "webm": {"video/webm"},
       "m4v": {"video/x-m4v", "video/mp4"},
   }
   ```

   `/upload-url` recibe `{"filename", "content_type"}`. Responde **400** si el nombre no
   tiene extensión, si la extensión no está en `TIPOS`, o si `content_type` viene y no
   está en los tipos de esa extensión. El tipo que se firma es el declarado, o el
   primero de la extensión si vino vacío. La key termina en la extensión (las pruebas
   aceptan mayúsculas o minúsculas).
2. Firmar el `Content-Type` en SigV4: en `presign_put(..., content_type)`,
   `X-Amz-SignedHeaders = "content-type;host"` y en la petición canónica
   `content-type:{ct}\nhost:{host}\n` como cabeceras canónicas y
   `content-type;host` como lista de firmadas. Así R2 rechaza un `PUT` con otro tipo.
3. Responder `{"key", "url", "content_type"}`.
4. Clientes: `form.js` y `app.js` deben mandar `content_type: file.type` al pedir la
   URL y **siempre** `Content-Type: <content_type devuelto>` en el `PUT` (hoy
   `app.js` lo omite si `file.type` está vacío, algo común con HEIC). Sube `CACHE` en
   `public/app/sw.js` (`publicar-v8` → `publicar-v9`) para que la PWA tome el JS nuevo.
5. La regla CORS del bucket ya permite la cabecera `content-type` (ver comentario en
   `wrangler.toml`); verifica que siga así.

**Pruebas.** `test_subida_rechaza_tipos_peligrosos` (9 casos),
`test_url_firmada_fija_el_content_type`. Deben seguir pasando
`test_subida_acepta_fotos_y_videos` y `test_url_firmada_vence_pronto`. Prueba a mano
una subida real desde la app y desde el panel antes de cerrar.

**Antes de desplegar.** Revisa que el bucket no tenga ya objetos `.html`, `.htm`,
`.svg`, `.xhtml` o `.js` (con la API S3 de R2, por ejemplo `aws s3 ls
s3://cms-media --endpoint-url https://<account>.r2.cloudflarestorage.com`, o en el
dashboard). Ver también la sugerencia de cabeceras en `media.` (sección 7).

### CMS-05 — Keys de R2 que manda el cliente (Baja)

**Dónde.** `src/app_api.py`: crear nota (`file.key`), fotos (`files[].key`) y video
(`file.key`); y los `uploads.delete_file(...)` al borrar o reemplazar (alrededor de
las líneas 221, 333, 401, 430, 489 y 504).

**Qué pasa.** La key se guarda tal como llega. Al borrar la publicación, el Worker
borra ese objeto de R2: con una key ajena (la de otra publicación, `../otro`, otra
carpeta) se borra un archivo que no es de esa publicación. Comprobado: la key `../otro`
termina en `cms_media.delete`. Hace falta sesión en el CMS.

**Arreglo.**

```python
_KEY_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}")

def key_valida(key):
    # fullmatch, no match(...$): con $ la key "x.jpg\n" pasa (el $ calza antes del \n final)
    return isinstance(key, str) and _KEY_OK.fullmatch(key) is not None and ".." not in key
```

- Responder 400 si alguna key no es válida (notas, fotos y videos).
- Antes de `delete_file`, borrar solo si nadie más usa la key, por ejemplo con un
  helper `borrar_si_huerfano(env, key)` que se llama **después** de borrar la fila y
  consulta `SELECT (SELECT COUNT(*) FROM entry WHERE file_path = ?) + (SELECT COUNT(*)
  FROM note WHERE file_path = ?)`; si da 0, borra en R2.
- Más estricto (opcional): que `/upload-url` registre las keys que emite y que crear
  publicaciones solo acepte keys emitidas en la última hora.

**Pruebas.** `test_key_de_r2_con_formato_seguro` (5 keys × 3 rutas),
`test_no_borra_archivo_que_otra_publicacion_usa`.

### CMS-06 — Sin cabeceras de seguridad (Media)

**Dónde.** Respuestas de FastAPI (`/panel`, `/form`, `/editar/{id}`, `/app/api/*`) y
estáticos que sirve Workers Assets (`public/app/*`, `public/static/*`).

**Qué pasa.** Sin `frame-ancestors`/`X-Frame-Options`, otra página puede incrustar el
panel en un iframe y engañarte para hacer clic (clickjacking). Sin CSP, un XSS no tiene
segunda barrera. Las respuestas de `/app/api/*` con datos privados (por ejemplo los
correos de suscriptores) no llevan `Cache-Control: no-store` y pueden quedar en la
caché del disco.

**Arreglo.**

1. Middleware de cabeceras en `src/main.py`:

   ```python
   _CSP_PANEL = (
       "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' https://media.javierfuenzam.com blob: data:; "
       "media-src 'self' https://media.javierfuenzam.com blob:; "
       "connect-src 'self' https://f4d45bb160f96ca211298a8658c8cf08.r2.cloudflarestorage.com; "
       "font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
       "frame-ancestors 'none'"
   )

   @app.middleware("http")
   async def cabeceras_de_seguridad(request: Request, call_next):
       resp = await call_next(request)
       h = resp.headers
       h.setdefault("X-Content-Type-Options", "nosniff")
       h.setdefault("Referrer-Policy", "same-origin")
       if h.get("content-type", "").startswith("text/html"):
           h.setdefault("Content-Security-Policy", _CSP_PANEL)
           h.setdefault("X-Frame-Options", "DENY")
       if request.url.path.startswith("/app/api/"):
           h["Cache-Control"] = "no-store"
       return resp
   ```

   El panel usa un `<style>` en línea (`src/views.py`), por eso `style-src` lleva
   `'unsafe-inline'`; los scripts son todos archivos de `/static/`. EasyMDE ya tiene
   `autoDownloadFontAwesome: false` y `spellChecker: false` (`cms-editor.js`), así que
   no pide nada a CDNs. El host de `connect-src` es el endpoint S3 de R2
   (`R2_ACCOUNT_ID`): cámbialo si cambia la cuenta.

2. `public/_headers` (Workers Static Assets lo lee y no lo sirve; después de desplegar,
   `https://cms.javierfuenzam.com/_headers` no debe devolver el archivo):

   ```
   /app/*
     Content-Security-Policy: default-src 'self'; script-src 'self' 'sha256-Ii6WawjyMSvTDzSqYbUchusrrOJ16eADDp/zfR7q7fk='; style-src 'self'; img-src 'self' https://media.javierfuenzam.com blob: data:; media-src 'self' https://media.javierfuenzam.com blob:; connect-src 'self' https://f4d45bb160f96ca211298a8658c8cf08.r2.cloudflarestorage.com; worker-src 'self'; manifest-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'
     X-Content-Type-Options: nosniff
     X-Frame-Options: DENY
     Referrer-Policy: same-origin

   /static/*
     Content-Security-Policy: default-src 'none'; frame-ancestors 'none'
     X-Content-Type-Options: nosniff
   ```

   El hash `sha256-Ii6W…` es el del `<script>` en línea del tema en
   `public/app/index.html`. Si ese script cambia, la prueba te dice el hash nuevo
   (o calcúlalo con `printf '%s' '<contenido exacto>' | openssl dgst -sha256 -binary | base64`).
   **Ojo:** `app.js` ponía los estilos con `setAttribute('style', ...)` (en `h()`), y
   `style-src 'self'` lo bloquea; la corrección pone `el.style.cssText = ...`, que la CSP
   sí permite (ver sección 9).

**Pruebas.** `test_paginas_del_panel_con_cabeceras`, `test_api_privada_no_se_cachea`,
`test_estaticos_con_cabeceras`.

**Verificar.** Abre la app y el panel con la consola del navegador abierta: no debe
haber errores «Refused to …» de CSP al listar, subir una foto (PUT a R2), ver
previsualizaciones y videos, y registrar el service worker.

### CMS-07 — `GET /init` modifica la base (Baja)

**Qué pasa.** `GET /init` corre `init_db` (`CREATE TABLE IF NOT EXISTS ...`). Un GET con
efectos se puede disparar con un `<img src>` o un enlace, y el middleware de CMS-03 no
revisa los GET.

**Arreglo.** Cambiarlo a `@app.post("/init")` (queda protegido por Access y CMS-03) o
eliminarlo y aplicar el esquema con `npx wrangler d1 execute cms --remote ...`.
Actualiza el README y el comentario de `src/app_db.py`, que dicen «GET /init». Con POST
se llama desde la consola del navegador en una página del CMS:
`fetch('/init', {method: 'POST'})`.

**Pruebas.** `test_init_no_es_get` (espera 404 o 405).

### CMS-08 — Saltos de línea en el asunto del newsletter (Baja)

**Qué pasa.** El asunto sale del título de la publicación o del campo `subject`, sin
limpiar. Hoy el correo se manda por la API JSON de Email Sending, así que no es una
inyección de cabeceras SMTP directa, pero un `\r\n` en un asunto es un riesgo
innecesario si cambia el transporte.

**Arreglo.** Donde se arma el asunto en `src/newsletter.py` (para preview y envío):
`asunto = " ".join(asunto.split())`.

**Pruebas.** `test_asunto_sin_saltos_de_linea` (por título y por `subject`).

---

## 3. API (`Api-Web-Personal`)

En esta sección «la app» es `src/api.py` (`app = FastAPI()` y `CORSMiddleware` con
`allow_origins=["*"]`).

### API-01 — `limit` sin tope (Media)

**Dónde.** `src/api.py`: `/api/photos` y `/api/videos` (`limit: int = 24`, `offset`),
`/api/posts` (`limit: int | None = None`). `src/db.py` pasa el valor directo a
`LIMIT ? OFFSET ?`.

**Qué pasa.** En SQLite, `LIMIT -1` no tiene límite: `?limit=-1` o `?limit=100000`
devuelven toda la tabla, y `/api/posts` sin `limit` también. Cualquiera puede generar
lecturas caras en D1 (se cobran por filas leídas) con una petición barata.

**Arreglo.**

```python
from typing import Annotated
from fastapi import Path, Query

Limite = Annotated[int, Query(ge=1, le=200)]
Desplazamiento = Annotated[int, Query(ge=0, le=1_000_000)]

async def get_photos(..., limit: Limite = 24, offset: Desplazamiento = 0): ...
async def get_posts(request: Request, limit: Limite = 200, offset: Desplazamiento = 0): ...
```

El sitio pide como máximo `limit=200` (`escritos.js`, `escrito.js`, `foto.js`); el blog
usa su propio `limit`. **Cuando haya más de 200 escritos**, `escritos.js` y
`escrito.js` tendrán que paginar.

**Pruebas.** `test_limit_tiene_tope` (acepta 200 con ≤200 elementos o 422);
`test_limite_maximo_razonable_funciona` debe seguir pasando.

### API-12 — Enteros enormes responden 500 (Baja)

**Qué pasa.** `/api/entries/999…9` (25 dígitos), `offset`, `limit`, `is_analog`, la
`page` del libro: el número llega a D1, que no lo puede representar, y la API responde
500.

**Arreglo.** Rangos en todos los enteros de la URL: ids
`Annotated[int, Path(ge=1, le=2**31 - 1)]`, `offset` como en API-01,
`is_analog: Annotated[int | None, Query(ge=0, le=1)]`, y en `list_guestbook`
`page: Annotated[int, Query(le=100_000)]` (mantén el recorte actual de negativos o
usa `ge=1`; la prueba acepta 200 o 422).

**Pruebas.** `test_enteros_enormes_no_rompen_la_api` (7 rutas).

### API-02 — Sin tope de etiquetas (Baja)

**Qué pasa.** `?tags=a,b,c,...` agrega un parámetro SQL por etiqueta. D1 acepta como
máximo 100 parámetros por consulta: con 150 etiquetas, 500.

**Arreglo.** En `_parse_tags` o en la ruta: más de 10 etiquetas → 400 (o 422).

**Pruebas.** `test_demasiadas_etiquetas_se_rechazan`.

### API-10 — Sin tope de tamaño del cuerpo (Baja)

**Qué pasa.** `POST /api/guestbook` y `/api/newsletter/subscribe` leen y parsean el
cuerpo completo antes de validar los largos.

**Arreglo.** Middleware: si `request.method == "POST"` y `Content-Length` pasa de
16 KB → `413`. Si no hay `Content-Length` (cuerpo por partes), leer como máximo ese
tope. Regístralo junto al de API-06 (ver el orden ahí).

**Pruebas.** `test_cuerpo_gigante_responde_413`.

### API-06 — Escrituras desde cualquier origen (Media)

**Qué pasa.** Con `allow_origins=["*"]`, el preflight de un `POST` desde cualquier
sitio responde `Access-Control-Allow-Origin: *`. Una página ajena puede hacer que el
navegador de cada visitante firme el libro o suscriba correos, cada uno con su propia
IP, lo que esquiva el límite por IP (spam distribuido y correos de confirmación a
terceros).

**Arreglo.** Lecturas públicas desde cualquier origen (sigue igual); escrituras solo
desde el sitio y desde la propia API (las páginas de confirmar y darse de baja tienen
formularios que el navegador manda con `Origin: https://api.javierfuenzam.com`). Sin
`Origin` se permite: Gmail y Yahoo hacen la baja en un clic (RFC 8058) desde sus
servidores, sin `Origin`.

```python
@app.middleware("http")
async def escrituras_solo_desde_el_sitio(request: Request, call_next):
    env = request.scope["env"]
    permitidos = {env_str(env, "SITE_BASE").rstrip("/"), env_str(env, "API_BASE").rstrip("/")}
    origen = request.headers.get("origin")
    preflight_post = (request.method == "OPTIONS"
                      and request.headers.get("access-control-request-method", "").upper() == "POST")
    if (request.method == "POST" or preflight_post) and origen is not None and origen not in permitidos:
        return JSONResponse({"ok": False, "error": "origin", "message": "Origen no permitido."},
                            status_code=403)
    return await call_next(request)
```

**El orden importa:** `CORSMiddleware` responde el preflight él solo, así que este
middleware tiene que ser **más externo**. En Starlette el último middleware registrado
es el más externo: decláralo **después** de `app.add_middleware(CORSMiddleware, ...)`.

No reemplaza un límite de verdad (alguien puede mandar POST desde un servidor, sin
`Origin`): ver la regla de rate limiting en la sección 7.

**Pruebas.** `test_escrituras_solo_desde_el_sitio`;
`test_lecturas_publicas_desde_cualquier_origen` y `test_cors_nunca_con_credenciales`
deben seguir pasando.

### API-09 — Sin tope de confirmaciones por destinatario (Media)

**Dónde.** `src/subscribe.py`: reenvía la confirmación si la última tiene más de
`RESEND_AFTER_MIN = 10` minutos.

**Qué pasa.** Cualquiera puede hacer que tu dominio mande un correo de confirmación a
la misma víctima cada 10 minutos, sin fin (144 al día, cambiando de IP). Es acoso con
tu nombre, quema la reputación del remitente y gasta la cuota de Email Sending.

**Arreglo.** Tope de 3 confirmaciones por suscriptor en 24 horas. Tabla nueva en
`sql/guestbook_newsletter.sql` **y** en `Web_Personal_CMS/tests/guestbook_newsletter.sql`:

```sql
CREATE TABLE IF NOT EXISTS newsletter_confirm_log (
  subscriber_id INTEGER NOT NULL,
  sent_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_newsletter_confirm_log ON newsletter_confirm_log (subscriber_id, sent_at);
```

En `_send_confirmation`: si `SELECT COUNT(*) FROM newsletter_confirm_log WHERE
subscriber_id = ? AND sent_at > ?` (con `ago_iso(hours=24)`) da 3 o más, **no mandar**
y responder el mismo mensaje de siempre (no revelar nada). Si se manda, insertar la
fila. Cubre las tres ramas (nuevo, pendiente, re-suscripción). Opcional: que el cron
del CMS borre filas de más de 2 días.

**Pruebas.** `test_tope_de_confirmaciones_por_destinatario`.

**Antes de desplegar.** Aplicar la tabla en la D1 remota:
`npx wrangler d1 execute cms --remote --command "CREATE TABLE IF NOT EXISTS ...; CREATE INDEX IF NOT EXISTS ..."`.

### API-03 — El enlace de confirmación confirma con GET (Media)

**Dónde.** `src/subscribe.py`, `@router.get("/api/newsletter/confirm")`.

**Qué pasa.** Los filtros de seguridad del correo (Safe Links de Microsoft, Mimecast,
etc.) abren los enlaces para revisarlos. Basta con que el correo llegue a una bandeja
así para que la suscripción quede confirmada sin que la persona haga nada: el doble
opt-in deja de probar el consentimiento. La baja ya se hace bien (GET muestra un
botón, POST da de baja); la confirmación tiene que hacer lo mismo.

**Arreglo.** `GET /api/newsletter/confirm?token=…` muestra una página con
`<form method="post" action="…/api/newsletter/confirm?token=…"><button>confirmar</button></form>`
(como `unsubscribe_page`) y **no cambia nada**. `POST` activa la suscripción. El enlace
del correo no cambia.

**Pruebas.** `test_confirmar_requiere_post`.

### API-11 — El enlace de confirmación no vence (Baja)

**Arreglo.** En el `POST` de confirmar, si `confirm_sent_at` (o `created_at` si es
nulo) tiene más de 7 días (`ago_iso(days=7)`), mostrar «Este enlace venció, suscríbete
de nuevo» y dejar la fila en `pending`. Sugerido: purgar los `pending` de más de 30
días en el cron del CMS (datos personales que no sirven).

**Pruebas.** `test_enlace_de_confirmacion_vence` (usa el helper `confirmar()`, que
hace POST y, si recibe 405, GET).

### API-05 — Sal pública en el hash de IP (Media)

**Dónde.** `src/common.py`, `client_ip_hash`: `sha256(f"{salt}:{ip}")` con
`salt = IP_SALT or "web-personal"`.

**Qué pasa.** Si el secreto `IP_SALT` no existe, la sal es pública (está en el repo).
Hay 2³² IPv4: quien obtenga una copia de la D1 (respaldo, filtración) revierte todos
los `ip_hash` a IPs en minutos.

**Arreglo.** HMAC con un secreto; si `IP_SALT` falta, usar como clave otro secreto que
sí existe, nunca una constante:

```python
def client_ip_hash(request, env):
    """HMAC-SHA256(secreto, ip). No guardamos la IP en claro."""
    ip = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "")
    clave = getattr(env, "IP_SALT", None) or getattr(env, "EMAIL_API_TOKEN", None) or ""
    if not clave:
        raise RuntimeError("falta el secreto IP_SALT")
    return hmac.new(clave.encode(), ip.encode(), hashlib.sha256).hexdigest()
```

Cambiar el hash solo reinicia el límite por IP de los próximos minutos; nada más
depende de los valores viejos.

**Pruebas.** `test_hash_de_ip_no_usa_sal_publica`; `test_hash_de_ip_no_guarda_la_ip` y
`test_hash_ip_usa_cf_connecting_ip` deben seguir pasando.

**Antes de desplegar.**

```sh
npx wrangler secret list --name api-web-personal
openssl rand -hex 32 | npx wrangler secret put IP_SALT --name api-web-personal
```

**Ojo:** el Worker desplegado se llama `api-web-personal`: Workers Builds conecta el repo a
ese nombre. Hasta esta corrección, `name` en `wrangler.toml` decía `web-personal-cms-api`, un
Worker que no existe; un `wrangler deploy` o `secret put` a mano con ese nombre crea otro Worker.
Ahora `name = "api-web-personal"`. Confirma con `secret list` que `EMAIL_API_TOKEN`,
`IP_SALT`, `NEWSLETTER_REPLY_TO` y `GUESTBOOK_NOTIFY_TO` están en el Worker correcto.

### API-07 — URL del sitio web de una firma demasiado permisiva (Baja)

**Dónde.** `src/guestbook.py`, `normalize_website`.

**Qué pasa.** Acepta `"`, `'`, `<`, `>`, `\`, caracteres de control y
`usuario:clave@`. Hoy no hay XSS porque el sitio y el aviso al dueño escapan (las
pruebas lo confirman), pero depende de que todo lugar que muestre la URL escape bien.
Y `https://google.com:x@evil.com` parece de google.com y lleva a evil.com.

**Arreglo.** Rechazar (`ValueError`, que ya se traduce a 400) si la URL tiene algún
carácter de `"'<>\` o espacios, cualquier carácter con código < 33 o 127, o si
`parsed.username` o `parsed.password` existen, o si el puerto no es numérico
(`parsed.port` lanza `ValueError`).

**Pruebas.** `test_sitio_web_solo_url_limpia` (7 casos).

### API-04 — Sin cabeceras de seguridad (Baja)

**Qué pasa.** Las páginas HTML de confirmar y darse de baja (`_page` en
`src/subscribe.py`) llevan el token en la URL y no mandan CSP, `nosniff` ni
`Referrer-Policy`. El JSON tampoco manda `nosniff`.

**Arreglo.** Middleware:

```python
@app.middleware("http")
async def cabeceras_de_seguridad(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    if resp.headers.get("content-type", "").startswith("text/html"):
        resp.headers.setdefault("Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
    return resp
```

`_page` solo usa un `<style>` en línea y un formulario que apunta a la misma API.

**Pruebas.** `test_paginas_html_con_cabeceras_de_seguridad`, `test_json_con_nosniff`.

### API-08 — Documentación automática pública (Baja)

**Arreglo.** `app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)`. Swagger
además carga JS de un CDN.

**Pruebas.** `test_sin_documentacion_automatica`.

---

## 4. Blog (`Blog-Web-Personal`)

### BLOG-01 — El slug se pega sin validar en la URL de la API (Baja)

**Dónde.** `src/api_client.py`, `get_post_by_slug`:
`f"{base}/api/entries/by-slug/{slug}"`.

**Qué pasa.** El slug sale de la URL del blog ya decodificado: `/a%3Flimit%3D1000` llega
como `a?limit=1000` y cambia la petición a la API (parámetros extra, `#` corta el
resto, `..` sube de carpeta). La API es pública, así que el impacto es bajo, pero el
blog no debería dejar que el visitante arme sus peticiones internas.

**Arreglo.** En `api_client.get_post_by_slug` (no solo en la ruta):

```python
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._~-]{0,199}")

async def get_post_by_slug(base, slug):
    if not _SLUG.fullmatch(slug or "") or ".." in slug:
        return None          # la ruta responde la 404 de siempre
    return await _get_json(f"{base}/api/entries/by-slug/{quote(slug, safe='')}")
```

El CMS genera slugs con `[a-z0-9-]`, así que ningún slug real queda fuera.

**Pruebas.** `test_slug_no_altera_la_peticion_a_la_api` (6 casos).

### BLOG-02 — Sin cabeceras de seguridad (Baja)

**Arreglo.** Middleware en `src/main.py`: `X-Content-Type-Options: nosniff` en todo;
en HTML, `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline';
img-src https: data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'` y
`Referrer-Policy: strict-origin-when-cross-origin`. El blog no usa JavaScript; los
estilos van en un `<style>` en línea (`views.py`); las imágenes de los escritos vienen
de `media.javierfuenzam.com` u otros hosts https.

**Pruebas.** `test_cabeceras_de_seguridad` (`/`, `/hola`, `/rss.xml`, `/no-existe`).

### BLOG-03 — `mistune` sin versión mínima (Baja)

**Qué pasa.** La seguridad del markdown depende de mistune 3 (`escape=True` escapa el
HTML crudo y mistune 3 neutraliza `javascript:` en enlaces; las pruebas lo verifican
con 3.x). `pyproject.toml` dice solo `"mistune"` y no hay `uv.lock`.

**Arreglo.** `dependencies = ["fastapi", "jinja2", "mistune>=3,<4"]`, generar y
**commitear** `uv.lock`, y corregir el comentario de `src/render.py` (líneas ~17-18),
que dice que mistune no neutraliza `javascript:`: con mistune 3 sí lo hace.

**Pruebas.** `test_mistune_fijado_a_version_segura`.

### BLOG-04 — Documentación automática pública (Baja)

**Arreglo.** `app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)`. Después
`/docs` cae en `/{slug}` y responde la 404 del blog.

**Pruebas.** `test_sin_documentacion_automatica`.

---

## 5. Sitio (`Web-Personal`)

### WEB-01 — Sin cabeceras de seguridad (Media)

**Qué pasa.** El sitio muestra contenido de la API (firmas del libro, escritos en
markdown) que pasa por el sanitizador `limpiarHTML`. Las pruebas muestran que hoy
resiste todos los payloads probados, pero no hay segunda barrera: si alguien encuentra
un bypass, el script corre sin restricciones, en el mismo sitio que el CMS (CMS-03).
Tampoco hay `frame-ancestors`, HSTS ni `nosniff`.

**Arreglo.** Crear `src/_headers`. Este contenido ya se validó con las pruebas: los 4
`todo` pasan, ningún test de XSS se rompe y no hay violaciones de CSP en 8 páginas.

```
/*
  Content-Security-Policy: default-src 'none'; script-src 'self' 'sha256-oggeJTJponOQ17HMAvH4SwnTmofMyRpXHhbEoceDeRY='; style-src 'self' 'unsafe-inline'; img-src 'self' https:; connect-src https://api.javierfuenzam.com; font-src 'self'; frame-src https://javierfuenzam.atabook.org; form-action 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; upgrade-insecure-requests
  X-Content-Type-Options: nosniff
  X-Frame-Options: DENY
  Referrer-Policy: strict-origin-when-cross-origin
  Permissions-Policy: camera=(), microphone=(), geolocation=(), payment=(), usb=()
  Strict-Transport-Security: max-age=31536000; includeSubDomains
  Cross-Origin-Opener-Policy: same-origin
```

- `sha256-ogge…` es el del script en línea del tema (el mismo en todas las páginas).
  Si lo cambias, la prueba «la CSP permite el script en linea del tema por su hash»
  te dice el hash nuevo.
- `style-src 'unsafe-inline'` hace falta por los ~48 `style="..."` de los HTML. Pasarlos
  a clases permitiría quitarlo (mejora menor).
- `frame-src` de atabook es para el respaldo del libro de visitas; quítalo junto con
  ese respaldo (sección 7).
- HSTS con `includeSubDomains` es seguro porque todos los subdominios están en
  Cloudflare con HTTPS. No agregues `preload` sin decidirlo aparte.

**Pruebas.** Las 4 `pendiente('WEB-01', ...)` de `tests/seguridad.test.mjs`: cámbialas
a `test(...)`.

**Antes de desplegar / verificar.** En Cloudflare Pages › proyecto › Settings › Build,
el directorio de salida tiene que ser `src` (el `_headers` va en la raíz de la
salida). Después: `curl -sI https://javierfuenzam.com/ | grep -i -E
'content-security|strict-transport|x-frame'` y recorrer el sitio con la consola
abierta buscando errores de CSP.

---

## 6. Lo que ya está bien (y las pruebas lo vigilan)

Estas pruebas pasan hoy y no deben romperse:

- **API:** no expone borradores ni datos privados en ninguna ruta pública; el libro solo
  publica campos públicos; consultas parametrizadas (inyección SQL en `album`, `tags`,
  `camera_model`, `film_stock`, fechas, slug y token); `X-Forwarded-For` no salta el
  límite por IP (usa `cf-connecting-ip`); no guarda la IP en claro; no revela si un
  correo está suscrito; tokens aleatorios de 32+ caracteres que rotan; rechaza correos
  con saltos de línea o cabeceras; los POST solo aceptan JSON; CORS nunca con
  credenciales; los errores no filtran trazas; `wrangler.toml` sin secretos; la baja es
  con POST y su página no refleja el token; el aviso al dueño escapa HTML y su asunto no
  tiene saltos de línea; el sitio web de una firma rechaza `javascript:` y otros
  esquemas.
- **CMS:** el panel y el formulario de edición escapan (XSS); el correo del newsletter
  escapa; los enlaces de las páginas solo aceptan http(s); inyección SQL en
  suscriptores y feed; el estado de moderación se valida; el JS del CMS no usa sinks
  HTML (`innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`); la URL
  firmada vence en ≤15 min y no filtra el secreto; `workers_dev` y `preview_urls` están
  apagados; el service worker no cachea datos.
- **Blog:** markdown escapa HTML crudo y neutraliza `javascript:`, `data:`,
  `vbscript:`; lista, post y RSS escapan; el RSS es XML válido; la 404 no refleja el
  slug.
- **Sitio:** 13 páginas sin XSS con datos maliciosos (incluye tema, slug y hash
  maliciosos); el sanitizador resiste los payloads uno por uno y conserva el contenido
  legítimo; enlaces del libro con `rel="noopener nofollow ugc"`; `target=_blank` con
  `noopener`; solo scripts propios; API por https; ningún dominio externo.
- No hay secretos en el historial de git de los cuatro repos.

---

## 7. Sugerencias fuera del código

Ordenadas por impacto. Ninguna tiene prueba automática: van en «Antes de desplegar» o
en una lista aparte.

1. **Cloudflare Access (CMS).** Política que cubra todo `cms.javierfuenzam.com`, solo
   tu correo; IdP con 2FA o passkeys (no «One-time PIN» solo por correo); duración de
   sesión de 7 a 14 días; cookie SameSite Lax/Strict y HttpOnly (CMS-03).
2. **Tokens de Cloudflare con mínimo privilegio.** El token S3 de R2 solo con escritura
   sobre `cms-media`; el de Email Sending solo para enviar. Rotarlos una vez al año o si
   se filtran (`npx wrangler secret put ...`).
3. **CORS de R2:** solo `PUT` desde `https://cms.javierfuenzam.com`, cabecera
   `content-type`.
4. **`media.javierfuenzam.com`:** Transform Rule (Response Header Modification) que
   agregue `X-Content-Type-Options: nosniff` y `Content-Security-Policy: sandbox;
   default-src 'none'; img-src 'self'; media-src 'self'`. Así, aunque se cuele un HTML,
   no ejecuta nada. Las imágenes y videos se siguen viendo en `<img>`/`<video>`.
5. **Rate limiting en el borde:** una regla de WAF Rate Limiting para `POST
   api.javierfuenzam.com/api/*` (por ejemplo 10 por minuto por IP). Más robusto que
   el límite en D1.
6. **Turnstile** en el libro de visitas y el newsletter en vez de «tres más cuatro»
   (`GUESTBOOK_ANSWER = "7"` está en el repo público, así que un bot lo lee).
7. **Correo:** SPF, DKIM y DMARC (`p=quarantine` o `reject`) para `javierfuenzam.com`;
   revisar los informes DMARC.
8. **Zona:** «Always Use HTTPS», TLS mínimo 1.2, HSTS en la zona, SSL «Full (strict)».
9. **GitHub:** 2FA en la cuenta, secret scanning y push protection en los cuatro repos,
   Dependabot (pip y npm).
10. **CI:** un workflow que corra las cuatro suites en cada PR, para que una regresión
    no llegue a producción.
11. **Datos personales:** la Ley 21.719 de protección de datos de Chile rige desde
    diciembre de 2026; revisa qué te aplica como persona que guarda
    correos de suscriptores e IPs con hash. Como mínimo: un aviso de privacidad en el
    newsletter y el libro, y purga periódica de `ip_hash` viejos y suscripciones
    pendientes (API-11).
12. **Respaldos:** `npx wrangler d1 export cms --remote --output cms-AAAA-MM-DD.sql`
    periódico (D1 Time Travel guarda 30 días en Workers Paid y 7 en Free) y copia del bucket R2. Guárdalos cifrados:
    tienen correos.
13. **Monitoreo:** Workers Logs/Observability activado en los tres Workers, y una
    alerta de Cloudflare ante picos de errores 5xx o de peticiones.
14. **Quitar el respaldo de atabook** del libro de visitas cuando la API esté estable
    (es un tercero incrustado; también sale de la CSP de WEB-01).
15. **Publicidad futura:** si se agrega Google Ad Manager u otro tercero, la CSP de
    WEB-01 tendrá que abrirse y ese script podrá leer toda la página. Evalúalo aparte y
    nunca en el CMS.

---

## 8. Otros hallazgos (no de seguridad)

- **El formulario de edición del panel antiguo crea una entrada nueva.** El EDIT de
  `/editar/{id}` termina haciendo POST multipart a `/form`. Si ya usas la app `/app/`,
  considera eliminar el panel antiguo completo (`/panel`, `/form`, `/editar`,
  `/entries/bulk`, `public/static/*`): menos superficie y elimina CMS-01, CMS-07 y parte
  de CMS-03 y CMS-06 de raíz.
- `Blog-Web-Personal/src/render.py`: comentario desactualizado sobre `javascript:`
  (BLOG-03).
- `Api-Web-Personal/wrangler.toml`: `name` decía `web-personal-cms-api`, pero el Worker
  desplegado (Workers Builds) es `api-web-personal`. Se cambió `name` y los comentarios a
  `api-web-personal` (API-05).
- Con el tope de 200 de API-01, `escritos.js` y `escrito.js` necesitarán paginación
  cuando haya más de 200 escritos.

---

## 9. Registro de la corrección

Los 25 hallazgos están corregidos, un commit por hallazgo (salvo los dos que se cerraron
juntos, ver abajo) y con las cuatro suites en verde sin ningún `xfail` ni `todo`. Lo que
sigue es lo que **no** coincide con el código orientativo de las secciones 2 a 5 y lo que
hay que hacer fuera del código.

### Desvíos y hallazgos de la corrección

- **API-04 ↔ API-06: `Origin: null` en confirmar y darse de baja.** Con
  `Referrer-Policy: no-referrer` (que exige la prueba de API-04) el navegador manda
  `Origin: null` en el POST del formulario, incluso al mismo origen, y el middleware de
  API-06 respondía 403: **los botones de las dos páginas dejaban de funcionar**. Ninguna
  prueba lo detectaba; salió al probarlo en Chromium. Solución: `/api/newsletter/confirm`
  y `/api/newsletter/unsubscribe` aceptan `null` (solo actúan con el token secreto del
  enlace); firmar y suscribir lo siguen rechazando. Cubierto por
  `test_botones_de_confirmar_y_baja_mandan_origin_null`.
- **CMS-06: `style-src 'self'` rompía la app.** `h()` de `public/app/app.js` usaba
  `setAttribute('style', ...)`, que esa CSP bloquea (decenas de estilos de la interfaz).
  Ahora usa `el.style.cssText`. Comprobado en Chromium con `public/_headers` aplicado:
  sin violaciones de CSP, y con el `h()` anterior sí las hay.
- **CMS-02:** una `kid` desconocida refresca las claves de Access (como mucho cada 5 min) y
  si Access no responde, 503 (no 401: no es culpa de la sesión). Se rechazan claves RSA de
  menos de 2048 bits.
- **CMS-04:** la firma SigV4 con `content-type` se comparó con botocore (misma firma con
  y sin tipo). `make_key` recorta los nombres largos para que la key siempre sea válida.
- **CMS-05:** la key se valida tal como llega (antes de `clean_str`, que recorta `\n`), el
  lote entero se valida antes de crear nada y el panel antiguo (`/form`, `/entries/bulk`)
  tiene la misma protección. Borrar o reemplazar borra el archivo de R2 solo si ninguna
  entry ni nota lo usa.
- **API-01 y API-12 van en un solo commit:** sus pruebas comparten `limit`/`offset`
  enormes y no se pueden cerrar por separado sin dejar un `XPASS(strict)`.
- **API-03:** `tests/test_subscribe.py` confirmaba con GET; ahora confirma con POST (es el
  cambio de contrato que pide el hallazgo).
- **API-07:** solo se recortan espacios (no `\t` ni `\n`) para que un tabulador final no
  se pierda y la URL se rechace, como pide la prueba.
- **API-09 y API-11:** el cron del CMS borra el registro de confirmaciones de más de 2
  días y las suscripciones `pending` de más de 30. Si falta la tabla nueva, el cron no
  se detiene. El enlace vencido responde 410.
- **API-10:** middleware ASGI puro; también corta cuerpos por partes sin `Content-Length`.
- **CMS-07:** además del código, el README dice `POST /init`.
- **BLOG-03:** se commiteó `uv.lock`.
- **Sigue abierto, fuera de los 25 hallazgos:** el formulario de edición del panel antiguo
  (sección 8) hace POST a `/form`; con el mismo slug choca con el único y vuelve con
  `?msg=Error`. Lo más simple es borrar el panel antiguo y quedarse con `/app/`.

### Antes de desplegar (todo lo que el código no puede hacer)

**Orden recomendado:** 1) D1 remota, 2) secretos, 3) API, 4) CMS, 5) sitio, 6) blog.

**D1 remota** (la tabla nueva de API-09; el cron del CMS tolera que falte, la API no):

```sh
npx wrangler d1 execute cms --remote --file=./sql/guestbook_newsletter.sql   # desde Api-Web-Personal
```

**API** (`api-web-personal`):

```sh
npx wrangler secret list --name api-web-personal        # deben estar EMAIL_API_TOKEN, IP_SALT, ...
openssl rand -hex 32 | npx wrangler secret put IP_SALT --name api-web-personal
```

- Sin `IP_SALT` se usa `EMAIL_API_TOKEN`; sin ninguno, la API responde 500.
- El enlace de confirmación de los correos ya enviados sigue sirviendo 7 días, pero ahora
  muestra un botón: confirmar es un clic más.
- Opcional, recomendado: regla de WAF Rate Limiting para `POST api.javierfuenzam.com/api/*`
  (sección 7, punto 5).

**CMS** (`web-personal-cms`): **si se despliega sin esto, no entra nadie** (falla cerrado).

1. En `wrangler.toml` rellenar `ACCESS_TEAM_DOMAIN` y `ACCESS_AUD` (hoy están vacíos a
   propósito; el AUD está en Zero Trust › Access › Applications › la app del CMS ›
   Overview). Van en el **mismo** despliegue.
2. `npx wrangler secret list --name web-personal-cms`: `APP_DEV` no debe aparecer.
3. Zero Trust: la aplicación debe cubrir `cms.javierfuenzam.com` con la ruta vacía;
   cookie SameSite = Lax y HTTP Only. Luego: `curl -sI https://cms.javierfuenzam.com/panel`
   y `.../static/form.js` deben redirigir a `*.cloudflareaccess.com`; y
   `https://cms.javierfuenzam.com/_headers` no debe devolver el archivo.
4. Probar con `npx wrangler dev`: que `get_jwks` funcione con `pyodide.http.pyfetch` (si
   no, usar `from js import fetch` como el blog) y que `request.url.scheme` sea `https`
   detrás de Cloudflare (CMS-03; si no, comparar contra una variable `CMS_ORIGIN`).
5. Revisar que el bucket no tenga objetos `.html`, `.htm`, `.svg`, `.xhtml` ni `.js`, y
   que la regla CORS siga permitiendo `PUT` con `content-type` desde el CMS.
6. Subir una foto y un video reales desde la app y desde el panel (CMS-04), y abrir la app
   con la consola: sin errores «Refused to …» (CMS-06). El `connect-src` lleva el endpoint
   S3 de R2 de la cuenta actual.
7. Llamar `POST /init` una vez (`fetch('/init', {method: 'POST'})` desde la consola de una
   página del CMS) ya no es necesario si las tablas existen.

**Sitio** (Cloudflare Pages): el directorio de salida debe ser `src` (el `_headers` va en
la raíz). Después: `curl -sI https://javierfuenzam.com/ | grep -i -E
'content-security|strict-transport|x-frame'` y recorrer el sitio con la consola abierta.
Con el tope de 200 de API-01, `escritos.js` y `escrito.js` necesitarán paginación cuando
haya más de 200 escritos.

**Blog:** nada fuera del código (el `uv.lock` ya está en el repo).
