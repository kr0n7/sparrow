"""Aviso de actualización y solicitud de actualización con un clic.

La imagen lleva su SHA en SPARROW_REVISION (build-arg REVISION). Una vez al
día, con caché en ajustes, se compara la versión instalada con la última
release pública de GitHub (sin credenciales; el paquete GHCR es privado y
exigiría token). Solo hay aviso si la release es estrictamente mayor en
semver que la instalada: un SHA distinto nunca basta, porque puede ser más
viejo (caché anterior a un despliegue) y ofrecería bajar de versión.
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

URL_RELEASE = "https://api.github.com/repos/kr0n7/sparrow/releases/latest"
TTL_SEGUNDOS = 24 * 3600
CLAVE_CACHE = "actualizacion.cache"
# Descargas e importaciones que bloquean actualizar.
ESTADOS_OCUPADOS = ("encolada", "descargando")


def revision_actual() -> str:
    return os.environ.get("SPARROW_REVISION", "").strip()


def ruta_solicitud() -> Path:
    return Path(os.environ.get("SPARROW_DATA_DIR", "/data")) / "actualizar.solicitud"


def _semver(v: str | None) -> tuple[int, ...] | None:
    if not v:
        return None
    partes = v.strip().lstrip("v").split(".")
    try:
        return tuple(int(x) for x in partes[:3])
    except ValueError:
        return None


async def _ultima_release() -> tuple[str, str] | None:
    """(versión, SHA del tag) de la última release; None si algo falla.

    Se aplica el commit exacto del tag, no la punta de main, para que lo
    instalado sea siempre la versión anunciada.
    """
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(URL_RELEASE, headers={"Accept": "application/vnd.github+json"})
            r.raise_for_status()
            tag = (r.json().get("tag_name") or "").strip()
            if not tag or _semver(tag) is None:
                return None
            r = await c.get(
                f"https://api.github.com/repos/kr0n7/sparrow/git/ref/tags/{tag}",
                headers={"Accept": "application/vnd.github+json"},
            )
            r.raise_for_status()
            obj = r.json().get("object") or {}
            sha = obj.get("sha")
            if obj.get("type") == "tag" and sha:  # tag anotado: dereferenciar
                r = await c.get(
                    f"https://api.github.com/repos/kr0n7/sparrow/git/tags/{sha}",
                    headers={"Accept": "application/vnd.github+json"},
                )
                r.raise_for_status()
                sha = (r.json().get("object") or {}).get("sha")
            if not sha:
                return None
            return tag.lstrip("v"), sha
    except Exception:  # noqa: BLE001 - sin red no hay aviso, no un error
        return None


async def estado(s: AsyncSession) -> dict:
    actual = revision_actual()
    fila = await s.get(Ajuste, CLAVE_CACHE)
    cache = fila.valor if fila and isinstance(fila.valor, dict) else {}
    ahora = time.time()
    # La caché solo vale para la versión/revisión que la generó: tras
    # actualizar, la comprobación anterior describe otra instalación y se
    # rehace en el acto en vez de esperar al TTL.
    cache_valida = (
        cache.get("instalada") == __version__
        and cache.get("revision_instalada") == (actual or None)
    )
    if not cache_valida or ahora - float(cache.get("comprobado", 0)) >= TTL_SEGUNDOS:
        release = await _ultima_release()
        if release:
            version, sha = release
            cache = {
                "sha": sha,
                "version": version,
                "comprobado": ahora,
                "instalada": __version__,
                "revision_instalada": actual or None,
            }
            stmt = insert(Ajuste).values(clave=CLAVE_CACHE, valor=cache)
            stmt = stmt.on_conflict_do_update(
                index_elements=["clave"], set_={"valor": stmt.excluded.valor, "actualizado": func.now()}
            )
            await s.execute(stmt)
            await s.commit()
        elif not cache_valida:
            cache = {}  # comprobación fallida: ningún aviso, nunca uno falso
    ultimo = cache.get("sha") or None
    version_disponible = cache.get("version") or None
    # Única condición de aviso: release estrictamente mayor en semver y con
    # SHA aplicable. Igual o menor (incluida caché vieja) no avisa jamás.
    hay = bool(
        ultimo
        and _semver(version_disponible) is not None
        and _semver(__version__) is not None
        and _semver(version_disponible) > _semver(__version__)
    )
    return {
        "version_actual": __version__,
        "version_disponible": version_disponible if hay else None,
        "revision_actual": actual or None,
        "revision_disponible": ultimo if hay else None,
        "hay_actualizacion": hay,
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
