"""Descarga parcial de packs de respaldo: solo los capítulos que faltan.

Cuando el último capítulo de una temporada solo sale dentro del megapack,
Sparrow coge el pack pero le dice al cliente de descargas que baje únicamente
los ficheros de los episodios pendientes (y sus subtítulos). El objetivo
(temporada y episodios TMDB) viaja en descargas.descarga.objetivo.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable

from sparrow.catalogo import parsear_release

from .cliente import ClienteTorrent, FicheroTorrent
from .importacion import EXT_SUBS, EXT_VIDEO, RE_MUESTRA

# Espera breve tras el grab a que se conozcan los ficheros del torrent: con
# .torrent es inmediato; con magnet hay que dejarlo correr para que baje los
# metadatos. Si no aparecen, el seguimiento (cada 60 s) lo reintenta.
ESPERA_FICHEROS_SEG = 20.0
INTERVALO_FICHEROS_SEG = 2.0

# nombre de fichero -> ReleaseInfo ya en numeración TMDB
Parsear = Callable[[str], Any]


def parseador(num) -> Parsear:
    """Parseo de nombres de fichero con traducción a TMDB si la serie tiene mapa
    (`num` es indexadores.numeracion_obra.Numeracion; sin mapa devuelve el parseo
    tal cual, salvo absolutos que la propia numeración resuelve)."""
    return lambda nombre: num.a_tmdb(parsear_release(nombre))


def _base(nombre: str) -> str:
    return nombre.replace("\\", "/").rsplit("/", 1)[-1]


def indices_queridos(ficheros: list[FicheroTorrent], temporada: int,
                     episodios: list[int], parsear: Parsear) -> list[int]:
    """Índices a descargar: vídeos de los episodios que faltan (temporada vacía
    en el nombre o la buscada; vale también el número absoluto) más los
    subtítulos con el mismo nombre base que un vídeo querido."""
    faltan = set(episodios)
    videos: list[FicheroTorrent] = []
    for f in ficheros:
        nombre = _base(f.nombre)
        if Path(nombre).suffix.lower() not in EXT_VIDEO or RE_MUESTRA.search(nombre):
            continue
        info = parsear(nombre)
        if info.temporadas and temporada not in info.temporadas:
            continue
        if faltan & set(info.episodios):
            videos.append(f)
        elif not info.episodios and info.episodio_absoluto is not None and info.episodio_absoluto in faltan:
            videos.append(f)
    queridos = {f.indice for f in videos}
    tallos = [Path(_base(f.nombre)).stem for f in videos]
    for f in ficheros:
        nombre = _base(f.nombre)
        if Path(nombre).suffix.lower() in EXT_SUBS and any(nombre.startswith(t) for t in tallos):
            queridos.add(f.indice)
    return sorted(queridos)


async def aplicar_seleccion(tr: ClienteTorrent, hash_: str, objetivo: dict,
                            parsear: Parsear) -> str:
    """Aplica la selección de ficheros de un pack de respaldo.

    Devuelve «aplicada», «sin_ficheros» (aún no se conocen: reintentar) o
    «sin_coincidencias» (ningún fichero casa con los episodios que faltan:
    quien llama debe quitar el torrent sin descargar el pack entero).
    """
    ficheros = await tr.ficheros(hash_)
    if not ficheros:
        return "sin_ficheros"
    queridos = indices_queridos(ficheros, objetivo["temporada"], objetivo["episodios"], parsear)
    if not queridos:
        return "sin_coincidencias"
    await tr.seleccionar(hash_, queridos)
    await tr.reanudar(hash_)
    return "aplicada"


async def aplicar_seleccion_esperando(tr: ClienteTorrent, hash_: str, objetivo: dict,
                                      parsear: Parsear) -> str:
    """Como aplicar_seleccion, esperando un poco a que aparezcan los ficheros
    (metadatos del magnet). Si no aparecen, devuelve «sin_ficheros» y el
    seguimiento lo reintenta en cada pasada."""
    limite = asyncio.get_running_loop().time() + ESPERA_FICHEROS_SEG
    while True:
        resultado = await aplicar_seleccion(tr, hash_, objetivo, parsear)
        if resultado != "sin_ficheros" or asyncio.get_running_loop().time() >= limite:
            return resultado
        await asyncio.sleep(INTERVALO_FICHEROS_SEG)
