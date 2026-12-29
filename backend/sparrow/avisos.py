"""Avisos a Home Assistant: notificaciones al móvil vía su API REST.

Se llama al servicio notify configurado (el mismo que usan los avisos del
NAS). El token de larga duración se lee en cada aviso del fichero montado en
el contenedor (ajustes().ha_token); nunca va en la base de datos ni en el
repo. Todo es «dispara y olvida»: un fallo se registra y jamás bloquea ni
rompe el trabajo que originó el aviso.

La URL por defecto es homeassistant.local, un nombre mDNS: dentro de un
contenedor en red bridge no resuelve (no hay avahi), así que si el nombre
falla por DNS se reintenta contra la puerta de enlace del contenedor, que
es el anfitrión donde suele vivir Home Assistant. El resultado, bueno o
malo, queda como evento visible en la GUI, no solo en el log.
"""
from __future__ import annotations

import logging
import socket
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

from sparrow.config import ajustes

log = logging.getLogger(__name__)

SERVICIO_NOTIFY = "notify/mobile_app_iphone_de_javier"


def _token() -> str | None:
    try:
        token = Path(ajustes().ha_token).read_text("utf-8").strip()
    except OSError:
        return None
    return token or None


def _puerta_enlace(ruta: str = "/proc/net/route") -> str | None:
    """Puerta de enlace por defecto del contenedor (= el anfitrión en bridge)."""
    try:
        lineas = Path(ruta).read_text("utf-8").splitlines()[1:]
    except OSError:
        return None
    for linea in lineas:
        campos = linea.split()
        if len(campos) >= 3 and campos[1] == "00000000" and campos[2] != "00000000":
            try:
                return socket.inet_ntoa(bytes.fromhex(campos[2])[::-1])
            except (ValueError, OSError):
                return None
    return None


def _es_fallo_dns(e: BaseException) -> bool:
    visto: set[int] = set()
    actual: BaseException | None = e
    while actual is not None and id(actual) not in visto:
        visto.add(id(actual))
        if isinstance(actual, socket.gaierror):
            return True
        texto = str(actual).lower()
        if "name or service not known" in texto or "temporary failure in name resolution" in texto:
            return True
        actual = actual.__cause__ or actual.__context__
    return False


async def _post(url: str, token: str, titulo: str, mensaje: str) -> httpx.Response:
    async with httpx.AsyncClient(timeout=10) as cli:
        return await cli.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json={"title": titulo, "message": mensaje},
        )


async def enviar(url_base: str, titulo: str, mensaje: str) -> tuple[bool, str]:
    """POST al servicio notify de Home Assistant. Devuelve (ok, detalle); nunca lanza."""
    token = _token()
    if not token:
        return False, "falta el token de Home Assistant (fichero no montado o vacío)"
    url = f"{url_base.rstrip('/')}/api/services/{SERVICIO_NOTIFY}"
    try:
        r = await _post(url, token, titulo, mensaje)
    except Exception as e:  # noqa: BLE001 - HA caído no debe tumbar nada
        partes = urlsplit(url)
        puerta = _puerta_enlace() if _es_fallo_dns(e) and partes.hostname else None
        if not puerta or puerta == partes.hostname:
            return False, f"sin respuesta de Home Assistant: {e}"
        # El nombre (mDNS) no resuelve dentro del contenedor: el anfitrión
        # es la puerta de enlace y ahí escucha Home Assistant.
        puerto = f":{partes.port}" if partes.port else ""
        url_puerta = urlunsplit(partes._replace(netloc=f"{puerta}{puerto}"))
        try:
            r = await _post(url_puerta, token, titulo, mensaje)
        except Exception as e2:  # noqa: BLE001
            return False, f"sin respuesta de Home Assistant: {e} (vía puerta de enlace {puerta}: {e2})"
        if r.status_code in (200, 201):
            return True, f"Home Assistant aceptó el aviso (vía puerta de enlace {puerta}: {partes.hostname} no resuelve en el contenedor)"
        return False, f"Home Assistant respondió {r.status_code} (vía puerta de enlace {puerta})"
    if r.status_code in (200, 201):
        return True, "Home Assistant aceptó el aviso"
    return False, f"Home Assistant respondió {r.status_code}"


async def _registrar_evento(ok: bool, titulo_obra: str, detalle: str) -> None:
    """El resultado queda en la GUI (eventos), no solo en el log del contenedor."""
    try:
        from sparrow import eventos
        from sparrow.db import fabrica

        async with fabrica()() as s:
            eventos.registrar(
                s,
                "aviso_ha" if ok else "aviso_ha_fallo",
                f"Aviso a Home Assistant {'enviado' if ok else 'no enviado'}: {titulo_obra}. {detalle}",
                nivel="info" if ok else "aviso",
            )
            await s.commit()
    except Exception:  # noqa: BLE001 - registrar nunca debe romper el aviso
        log.exception("no se pudo registrar el evento del aviso HA")


async def avisar_peticion_completada(titulo_obra: str, tipo: str, url_base: str) -> None:
    """Aviso de petición completada, pensado para lanzarse como tarea suelta."""
    clase = "Serie" if tipo == "serie" else "Película"
    ok, detalle = await enviar(
        url_base,
        f"Petición completada: {titulo_obra}",
        f"{clase} ya disponible en la biblioteca.",
    )
    if ok:
        log.info("aviso HA enviado: %s", titulo_obra)
    else:
        log.warning("aviso HA no enviado (%s): %s", titulo_obra, detalle)
    await _registrar_evento(ok, titulo_obra, detalle)
