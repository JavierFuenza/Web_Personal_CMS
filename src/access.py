"""Defensa extra para las rutas JSON de la app (/app/api/*).

El CMS vive detras de Cloudflare Access: el navegador manda la cookie de Access
y Access agrega `Cf-Access-Jwt-Assertion` a cada peticion autenticada. Exigir
esa cabecera evita que un despliegue sin Access quede abierto por accidente.
No valida la firma del JWT: la proteccion real es que el Worker solo sea
alcanzable por el host con Access (workers_dev y preview_urls apagados en
wrangler.toml). En dev local se puede saltar con APP_DEV = "1" en .dev.vars.
"""

from fastapi import HTTPException, Request


def require_access(request: Request):
    env = request.scope["env"]
    if getattr(env, "APP_DEV", None) == "1":
        return "dev"
    if not request.headers.get("cf-access-jwt-assertion"):
        raise HTTPException(status_code=401, detail="Falta la sesion de Cloudflare Access")
    return request.headers.get("cf-access-authenticated-user-email") or ""
