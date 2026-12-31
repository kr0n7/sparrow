"""Aviso de actualización y solicitud de actualización con un clic.

La imagen lleva su SHA en SPARROW_REVISION (build-arg REVISION). Una vez al
día, con caché en ajustes, se compara con el último commit de main en GitHub
(público, sin credenciales; el paquete GHCR es privado y exigiría token).
Aplicar no toca Docker desde el contenedor: deja una solicitud en /data que
recoge el ayudante de la NAS (docker/actualizar.sh), que respalda, construye,
recrea y restaura si la salud falla.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from sparrow import __version__
from sparrow.models import Ajuste, Descarga, Trabajo

URL_ULTIMO = "https://api.github.com/repos/kr0n7/sparrow/commits/main"
URL_RELEASE = "https://api.github.com/repos/kr0n7/sparrow/releases/latest"
TTL_SEGUNDOS = 24 * 3600
CLAVE_CACHE = "actualizacion.cache"
# Descargas e importaciones que bloquean actualizar.
ESTADOS_OCUPADOS = ("encolada", "descargando")


def revision_actual() -> str:
    return os.environ.get("SPARROW_REVISION", "").strip()


def ruta_solicitud() -> Path:
    return Path(os.environ.get("SPARROW_DATA_DIR", "/data")) / "actualizar.solicitud"


async def _ultimo_sha() -> str | None:
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(URL_ULTIMO, headers={"Accept": "application/vnd.github+json"})
            r.raise_for_status()
            return r.json().get("sha") or None
    except Exception:  # noqa: BLE001 - sin red no hay aviso, no un error
        return None


def _semver(v: str | None) -> tuple[int, ...] | None:
    if not v:
        return None
    partes = v.strip().lstrip("v").split(".")
    try:
        return tuple(int(x) for x in partes[:3])
    except ValueError:
        return None


async def _ultima_version() -> str | None:
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(URL_RELEASE, headers={"Accept": "application/vnd.github+json"})
            r.raise_for_status()
            return (r.json().get("tag_name") or "").lstrip("v") or None
    except Exception:  # noqa: BLE001
        return None


async def estado(s: AsyncSession) -> dict:
    actual = revision_actual()
    fila = await s.get(Ajuste, CLAVE_CACHE)
    cache = fila.valor if fila and isinstance(fila.valor, dict) else {}
    ahora = time.time()
    if ahora - float(cache.get("comprobado", 0)) >= TTL_SEGUNDOS:
        sha = await _ultimo_sha()
        if sha:
            cache = {"sha": sha, "version": await _ultima_version(), "comprobado": ahora}
            stmt = insert(Ajuste).values(clave=CLAVE_CACHE, valor=cache)
            stmt = stmt.on_conflict_do_update(
                index_elements=["clave"], set_={"valor": stmt.excluded.valor, "actualizado": func.now()}
            )
            await s.execute(stmt)
            await s.commit()
    ultimo = cache.get("sha") or None
    version_disponible = cache.get("version") or None
    nueva_version = bool(
        _semver(version_disponible) and _semver(__version__)
        and _semver(version_disponible) > _semver(__version__)
    )
    return {
        "version_actual": __version__,
        "version_disponible": version_disponible,
        "revision_actual": actual or None,
        "revision_disponible": ultimo,
        "hay_actualizacion": bool(nueva_version or (actual and ultimo and ultimo != actual)),
        "ocupado": await ocupado(s),
        "solicitada": ruta_solicitud().exists(),
    }


async def ocupado(s: AsyncSession) -> bool:
    descargas = (
        await s.execute(select(func.count()).select_from(Descarga).where(Descarga.estado.in_(ESTADOS_OCUPADOS)))
    ).scalar_one()
    trabajos = (
        await s.execute(select(func.count()).select_from(Trabajo).where(Trabajo.estado == "en_curso"))
    ).scalar_one()
    return bool(descargas or trabajos)


async def solicitar(s: AsyncSession) -> dict:
    """Deja la solicitud para el ayudante. Nunca con trabajo en curso."""
    e = await estado(s)
    if e["ocupado"]:
        return {**e, "ok": False, "detalle": "Hay descargas o importaciones en curso; espera a que terminen."}
    if not e["hay_actualizacion"]:
        return {**e, "ok": False, "detalle": "No hay actualización disponible."}
    ruta = ruta_solicitud()
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(e["revision_disponible"] + "\n")
    return {**e, "ok": True, "solicitada": True, "detalle": "Actualización solicitada; Sparrow se reiniciará en unos minutos."}
