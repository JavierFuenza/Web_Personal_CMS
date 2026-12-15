# Web_Personal_CMS

Un CMS para manejar los contenidos de mi pagina web.

Corre sobre **Cloudflare Workers (Python)** + **D1** (SQLite gestionado).
FastAPI se ejecuta sobre el servidor ASGI que provee el runtime de Workers.

## Setup

```bash
# 1. Crear la base D1 y copiar el database_id a wrangler.toml
npx wrangler d1 create cms

# 2. Aplicar el esquema
npx wrangler d1 execute cms --file=./sql/schema.sql

# 3. Dev local (Pyodide + D1 local via miniflare)
uv run pywrangler dev

# 4. Desplegar
uv run pywrangler deploy
```

Tras desplegar, `POST /init` tambien crea las tablas (idempotente; desde la consola del navegador, en una
pagina del CMS: `fetch('/init', {method: 'POST'})`). Panel en `/panel`.

## Notas de la migracion a Workers

- `db.py` usa el binding **async** `env.DB` (D1). El SQL va embebido (no hay
  filesystem en runtime). Parametros **posicionales** `?` (D1 no soporta `:nombre`).
- `main.py` expone `Default(WorkerEntrypoint)` y delega en FastAPI via `asgi.fetch`.
  El `env` se obtiene de `request.scope["env"]`.
- Las escrituras en D1 se auto-confirman por sentencia: `create_entry` ya no es
  una transaccion atomica con rollback como en SQLite local.
- Subida de archivos: `POST /form` sube a R2 (binding `BUCKET`) y guarda la key
  en `file_path`. Soporta single y batch (multiples archivos con metadata propia).
  Dimensiones de imagen via Pillow; `duration` de video queda NULL.
  Pendiente: URL publica del bucket y mostrar las imagenes en el panel.

## App para publicar desde el móvil (PWA)

En `/app/` hay una app instalable para publicar desde el teléfono, que hace
todo lo del panel completo: fotos (cámara o galería, en lote, con álbum,
etiquetas, cámara, película, analógica y fecha leída del EXIF; descripción y
etiquetas propias por foto), videos, notas cortas con foto opcional, escritos en
Markdown (borrador o publicado, con respaldo local mientras escribes y dirección
opcional). Cualquier publicación se edita con todos sus
campos o se borra (con su archivo en R2), y en el inicio se pueden seleccionar
varias para publicarlas, pasarlas a borrador o borrarlas de una vez.
En la pestaña «página» se editan los textos fijos del sitio: perfil, fijado,
página `/ahora` completa (la portada toma de ahí su lista corta), «me gusta», sitios que sigo y mis otras páginas
(`GET /app/api/pagina`, `PUT /app/api/pagina/{bloque}`; el sitio los lee de
`GET /api/site` en la API pública). También modera el libro de visitas y muestra las estadísticas del newsletter
cuando esos módulos están desplegados.

- Frontend: `public/app/` (HTML, CSS y JS sin build; `sw.js` cachea solo el
  cascarón, nunca los datos).
- API: `src/app_api.py` (rutas `/app/api/*`) y `src/app_db.py` (tablas `note`,
  `ahora_snapshot` y `site_text`). Las fotos se suben con la misma URL firmada del panel
  (`POST /upload-url`, PUT directo a R2).
- Autenticación: la de **Cloudflare Access** del panel. La app está en el mismo
  host, así que no hay tokens propios. Además, cada ruta del Worker (panel
  antiguo, `/upload-url`, `/init` y `/app/api`) valida el JWT de
  `Cf-Access-Jwt-Assertion` (firma RS256 con las claves del equipo de Access,
  `aud`, `iss`, `exp`; ver `src/access.py`) y responde 401 si falta o no es
  válido, para que un despliegue sin Access no quede abierto. Necesita
  `ACCESS_TEAM_DOMAIN` y `ACCESS_AUD` en `[vars]` de `wrangler.toml`: si faltan,
  no entra nadie. No hay `/docs` ni `/openapi.json`. En dev local:
  `APP_DEV = "1"` en `.dev.vars` (solo vale en `localhost`/`127.0.0.1`).

Puesta en marcha:

1. Desplegar y llamar `POST /init` una vez (`fetch('/init', {method: 'POST'})` en la consola, en una página del CMS) (crea `note`, `ahora_snapshot` y
   `site_text`; esta última también se crea sola al guardar por primera vez).
2. La política de Access debe cubrir todo el host del CMS (incluido `/app/`).
   Para que Access no se pueda saltar, `wrangler.toml` apaga la URL
   `*.workers.dev` y las URLs de vista previa por rama (`workers_dev = false`,
   `preview_urls = false`): usan la misma D1 y el mismo R2 de producción.
3. CORS del bucket R2: el origen del CMS ya debe estar permitido para `PUT`
   (es el mismo que usa el panel).
4. En el teléfono, abrir `https://<host-del-cms>/app/`, iniciar sesión en
   Access y elegir «Agregar a pantalla de inicio». La sesión dura lo que diga
   la política de Access (conviene subirla a 1 mes para esta app).

## Libro de visitas y newsletter (JSON para la app)

Detrás de Cloudflare Access como el resto del CMS, y con la misma cabecera
obligatoria que `/app/api` (`src/access.py`). Las tablas se crean con
`sql/guestbook_newsletter.sql` del repo Api-Web-Personal (misma D1 `cms`). La
API pública recibe las firmas y las suscripciones; aquí se modera y se envía.

| Método | Ruta | Qué hace |
| --- | --- | --- |
| GET | `/app/api/guestbook?status=pending\|approved` | Firmas `{items, total, counts}`. Cada una trae `flag` si parece spam. |
| PATCH | `/app/api/guestbook/{id}` | `{status?: "approved"\|"pending", reply?: string}`. "Aprobar y responder" es una sola llamada. `reply: ""` borra la respuesta. |
| DELETE | `/app/api/guestbook/{id}` | Borra la firma. |
| GET | `/app/api/newsletter/stats` | `{subscribers, pending_confirmation, unsubscribed, last_sent_at, sending}` |
| GET | `/app/api/newsletter/subscribers?status=active` | Lista de suscriptores. |
| POST | `/app/api/newsletter/preview` | `{kind, ids, intro?, subject?}` → `{subject, html, text}` |
| POST | `/app/api/newsletter/send` | Igual que preview. Con `test_to` manda una sola prueba; sin él avisa a todos. No repite un aviso del mismo contenido salvo `force: true`. |
| GET | `/app/api/newsletter/campaigns` | Últimos envíos con su avance. |
| POST | `/app/api/newsletter/campaigns/{id}/process` | Manda el siguiente lote sin esperar al cron. |

`kind` es `post`, `photo`, `video` (tabla `entry`) o `note`. Solo `photo` acepta
varios ids (un lote del mismo álbum se avisa como "35 fotos en …").

Desde Python: `await newsletter.notify_entry(env, "photo", [40, 41], intro=None)`.

El envío es por lotes de `NEWSLETTER_BATCH` correos (45 por defecto). El primero
sale al tiro y el cron de cada 5 minutos (`Default.scheduled`) manda el resto.
Si Email Service responde por cuota o límite de tasa, lo pendiente queda para
la próxima vuelta. Cada correo lleva su enlace de baja y `List-Unsubscribe`
con one-click (Gmail y Yahoo lo exigen).

Pruebas: `uv run --with fastapi --with jinja2 --with python-multipart --with httpx --with pytest pytest tests`
