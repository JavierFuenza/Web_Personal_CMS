"""Control de acceso del CMS (CMS-01 y CMS-02 en docs/seguridad.md).

El CMS vive detras de Cloudflare Access: Access firma un JWT (RS256) por cada
peticion autenticada y lo manda en `Cf-Access-Jwt-Assertion`. Aqui se valida ese
JWT de verdad: firma contra las claves publicas del equipo de Access, `aud` igual
al AUD de la aplicacion, `iss` igual al dominio del equipo, `exp` y `nbf` (30 s de
margen). El correo sale del JWT, no de una cabecera que cualquiera puede mandar.

Configuracion ([vars] de wrangler.toml, no son secretos):
  ACCESS_TEAM_DOMAIN = "https://<equipo>.cloudflareaccess.com"
  ACCESS_AUD = "<Application Audience (AUD) Tag>"
Sin ellas no entra nadie.

En dev local se puede saltar con APP_DEV = "1" en .dev.vars, y solo si el host es
localhost o 127.0.0.1: si APP_DEV llegara a produccion, no abre nada.

RS256 en Python puro: sin dependencias, funciona igual en Pyodide (Workers) y en
CPython (pruebas).
"""

import base64
import hashlib
import hmac
import json
import time

from fastapi import HTTPException, Request

# DigestInfo de SHA-256 para el relleno PKCS#1 v1.5 (RFC 8017, 9.2).
_DIGESTINFO_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")
_HOSTS_DEV = {"localhost", "127.0.0.1"}
_MARGEN = 30          # segundos de tolerancia para exp / nbf
_CACHE_SEG = 3600     # cuanto se guardan las claves publicas
_REFRESCO_MIN = 300   # un kid desconocido refresca las claves como maximo cada 5 min
_cache = {"claves": None, "vence": 0.0, "pedidas": 0.0}


def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _rs256_ok(entrada, firma, jwk):
    """Verifica una firma RSASSA-PKCS1-v1_5 con SHA-256."""
    if jwk.get("kty", "RSA") != "RSA":
        return False
    n = int.from_bytes(_b64d(jwk["n"]), "big")
    e = int.from_bytes(_b64d(jwk["e"]), "big")
    k = (n.bit_length() + 7) // 8
    if k < 256 or len(firma) != k:  # claves de menos de 2048 bits no
        return False
    s = int.from_bytes(firma, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    digest = _DIGESTINFO_SHA256 + hashlib.sha256(entrada).digest()
    esperado = b"\x00\x01" + b"\xff" * (k - len(digest) - 3) + b"\x00" + digest
    return hmac.compare_digest(em, esperado)


async def get_jwks(env):
    """Claves publicas de Access, cacheadas 1 h. Las pruebas reemplazan esta funcion."""
    if _cache["claves"] and _cache["vence"] > time.time():
        return _cache["claves"]
    from pyodide.http import pyfetch

    resp = await pyfetch(f"{env.ACCESS_TEAM_DOMAIN.rstrip('/')}/cdn-cgi/access/certs")
    if resp.status != 200:
        raise RuntimeError(f"Access respondio {resp.status} al pedir las claves")
    claves = (await resp.json())["keys"]
    ahora = time.time()
    _cache.update(claves=claves, vence=ahora + _CACHE_SEG, pedidas=ahora)
    return claves


async def _clave(env, kid):
    """La clave publica con ese kid. Si no esta, Access pudo rotar sus claves:
    se vuelven a pedir una vez (como maximo cada 5 min, para que un kid inventado
    no fuerce una peticion por visita)."""
    for intento in range(2):
        jwk = next((k for k in await get_jwks(env) if isinstance(k, dict) and k.get("kid") == kid), None)
        if jwk is not None or intento or time.time() - _cache["pedidas"] < _REFRESCO_MIN:
            return jwk
        _cache["vence"] = 0.0
    return None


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
    try:
        jwk = await _clave(env, cab.get("kid"))
    except Exception as e:
        raise HTTPException(status_code=503, detail="No se pudieron obtener las claves de Access") from e
    try:
        if jwk is None or not _rs256_ok(f"{cab_b64}.{carga_b64}".encode(), firma, jwk):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    ahora = time.time()
    auds = carga.get("aud") if isinstance(carga.get("aud"), list) else [carga.get("aud")]
    if aud not in auds or carga.get("iss") != equipo:
        return None
    exp, nbf = carga.get("exp"), carga.get("nbf", 0)
    if not isinstance(exp, (int, float)) or exp < ahora - _MARGEN:
        return None
    if not isinstance(nbf, (int, float)) or nbf > ahora + _MARGEN:
        return None
    return carga


async def require_access(request: Request):
    """Dependencia de FastAPI: el correo de la sesion de Access, o 401."""
    env = request.scope["env"]
    if getattr(env, "APP_DEV", None) == "1" and request.url.hostname in _HOSTS_DEV:
        return "dev"
    claims = await validar(env, request.headers.get("cf-access-jwt-assertion"))
    if claims is None:
        raise HTTPException(status_code=401, detail="Falta la sesion de Cloudflare Access")
    return claims.get("email") or ""
