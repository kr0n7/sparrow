"""Secretos en un TOML montado en el contenedor, nunca en la BBDD."""
import os
import tomllib
from pathlib import Path
from typing import Any

from sparrow.config import ajustes

_cache: dict[str, Any] | None = None
RUTA_ANTIGUA = Path("/run/secrets/ecoarr.toml")


class SecretoFaltante(KeyError):
    """Falta una clave en el TOML de secretos (la API responde 503)."""

    def __init__(self, clave: str):
        super().__init__(f"secreto no definido: {clave}")
        self.clave = clave


class SecretosSinPermiso(RuntimeError):
    """El fichero de secretos existe pero la app no puede leerlo (la API responde 503).

    Pasa cuando el fichero es `chmod 600` en el host pero su propietario no
    es el PUID/PGID del contenedor: dentro, la app corre como ese uid/gid y
    el 600 la deja fuera. El mensaje dice cómo arreglarlo sin abrir permisos.
    """

    def __init__(self, ruta: Path):
        uid, gid = os.getuid(), os.getgid()
        super().__init__(
            f"no se puede leer el fichero de secretos {ruta}: permiso denegado. "
            f"La app corre como uid {uid} / gid {gid} (PUID/PGID del contenedor), "
            "así que con chmod 600 el fichero debe ser de ese propietario. "
            f"En el host: sudo chown {uid}:{gid} secretos.toml (y chmod 600), "
            "o ajusta PUID/PGID en compose.yaml al propietario actual del fichero "
            "(id -u / id -g) y recrea el contenedor. No lo dejes legible para "
            "todo el mundo (644): son credenciales."
        )
        self.ruta = ruta


def _leer(ruta: Path) -> str:
    try:
        return ruta.read_text("utf-8")
    except PermissionError as e:
        raise SecretosSinPermiso(ruta) from e


def cargar(recargar: bool = False) -> dict[str, Any]:
    global _cache
    if _cache is None or recargar:
        ruta = Path(ajustes().secretos)
        try:
            texto = _leer(ruta)
        except FileNotFoundError:
            if RUTA_ANTIGUA == ruta:
                texto = None
            else:
                try:
                    texto = _leer(RUTA_ANTIGUA)  # montaje de instalaciones anteriores
                except FileNotFoundError:
                    texto = None
        _cache = tomllib.loads(texto) if texto is not None else {}
    return _cache


def secreto(clave: str) -> Any:
    """`secreto("mi_indexador.token")` o `secreto("mi_indexador")` para la sección. KeyError si falta."""
    valor: Any = cargar()
    for parte in clave.split("."):
        if not isinstance(valor, dict) or parte not in valor:
            raise SecretoFaltante(clave)
        valor = valor[parte]
    return valor


def existe(clave: str) -> bool:
    try:
        secreto(clave)
        return True
    except KeyError:
        return False
