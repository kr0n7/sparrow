"""Jellyfin como fuente de verdad de identificación y biblioteca.

El ecosistema bebía de dos fuentes: Jellyfin identificaba contra TMDB con
su criterio (y las correcciones manuales) y Sparrow volvía a adivinar la
misma obra desde el nombre del fichero, con otro umbral. Resultado: obras
que Jellyfin conoce y Sparrow ofrecía pedir. Aquí Sparrow lee de la API de
Jellyfin el mapa ruta de fichero -> TMDB y lo registra tal cual, sin
renombrar nada (renombrar ficheros sembrando rompería la siembra) y sin
re-identificar. El escaneo de disco queda para lo que Jellyfin aún no ha
visto; TMDB sigue siendo el catálogo de metadatos de ambos.

Configuración: ajuste «jellyfin» = {"url": "http://jellyfin:8096",
"rutas": {"remota": "/media", "local": "/volume1/plex"}} (cómo ve Jellyfin
la biblioteca y cómo la ve Sparrow) y la clave API en secretos,
[jellyfin] api_key. Sin ajuste o sin clave, no se sincroniza.
"""
from __future__ import annotations

from dataclasses import dataclass

import httpx

from sparrow import secretos


@dataclass
class ItemJellyfin:
    ruta: str          # ruta del fichero tal como la ve Sparrow
    tipo: str          # pelicula | serie
    tmdb_id: int
    temporada: int | None = None
    episodio: int | None = None


def _tmdb(item: dict) -> int | None:
    ids = item.get("ProviderIds") or {}
    for clave in ("Tmdb", "tmdb", "TMDB"):
        valor = ids.get(clave)
        if valor and str(valor).isdigit():
            return int(valor)
    return None


def mapear_ruta(ruta: str, rutas: dict | None) -> str:
    if not rutas:
        return ruta
    remota = (rutas.get("remota") or "").rstrip("/")
    local = (rutas.get("local") or "").rstrip("/")
    if remota and local and (ruta == remota or ruta.startswith(remota + "/")):
        return local + ruta[len(remota):]
    return ruta


def items_desde_api(series: list[dict], ficheros: list[dict],
                    rutas: dict | None) -> list[ItemJellyfin]:
    """Series (Id -> TMDB) + películas/episodios con Path -> mapa ruta/TMDB.

    Las películas salen de su ProviderIds; los episodios heredan el TMDB de
    su serie (SeriesId) y llevan temporada/episodio de Jellyfin. Las
    versiones alternativas (MediaSources) entran como ficheros de la misma
    obra. Sin TMDB en Jellyfin no se inventa: ese fichero lo juzgará el
    escaneo de disco."""
    tmdb_serie = {s["Id"]: _tmdb(s) for s in series if s.get("Id")}
    salida: list[ItemJellyfin] = []
    vistos: set[str] = set()
    for item in ficheros:
        tipo_item = item.get("Type")
        if tipo_item == "Movie":
            tipo, tmdb = "pelicula", _tmdb(item)
            temporada = episodio = None
        elif tipo_item == "Episode":
            tipo, tmdb = "serie", tmdb_serie.get(item.get("SeriesId") or "")
            temporada, episodio = item.get("ParentIndexNumber"), item.get("IndexNumber")
        else:
            continue
        if not tmdb:
            continue
        rutas_item = [item.get("Path")] + [m.get("Path") for m in item.get("MediaSources") or []]
        for ruta in rutas_item:
            if not ruta:
                continue
            local = mapear_ruta(ruta, rutas)
            if local in vistos:
                continue
            vistos.add(local)
            salida.append(ItemJellyfin(local, tipo, tmdb, temporada, episodio))
    return salida


async def leer_biblioteca(cfg: dict, cliente: httpx.AsyncClient | None = None) -> list[ItemJellyfin]:
    """Lee películas, series y episodios de la API de Jellyfin (paginado)."""
    url = (cfg.get("url") or "").rstrip("/")
    if not url:
        return []
    api_key = secretos.secreto("jellyfin.api_key")
    cabeceras = {"Authorization": f'MediaBrowser Token="{api_key}"'}
    propio = cliente is None
    cliente = cliente or httpx.AsyncClient(timeout=60)
    try:
        async def pedir(tipos: str) -> list[dict]:
            items: list[dict] = []
            inicio = 0
            while True:
                r = await cliente.get(f"{url}/Items", headers=cabeceras, params={
                    "Recursive": "true", "IncludeItemTypes": tipos, "CollapseBoxSetItems": "false",
                    "Fields": "Path,ProviderIds,MediaSources",
                    "StartIndex": inicio, "Limit": 500})
                r.raise_for_status()
                datos = r.json()
                lote = datos.get("Items") or []
                items.extend(lote)
                inicio += len(lote)
                if not lote or inicio >= int(datos.get("TotalRecordCount") or 0):
                    return items
        series = await pedir("Series")
        ficheros = await pedir("Movie,Episode")
    finally:
        if propio:
            await cliente.aclose()
    return items_desde_api(series, ficheros, cfg.get("rutas"))
