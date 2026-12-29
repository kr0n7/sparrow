"""Adopción de descargas huérfanas: torrents que ya están en el cliente de
descargas pero sin fila en descargas.descarga.

Pasa cuando el grab llegó al cliente pero el registro se perdió (rollback de
una pasada agotada, caída entre el grab y el commit, torrent añadido a mano o
por el stack anterior). Sin fila, el seguimiento no lo ve, no se importa y la
petición sigue pendiente quemando grabs al re-grabar lo mismo.

La reconciliación es conservadora: solo se adopta lo inequívoco. El torrent
tiene que estar en una carpeta de descarga del cliente (o llevar la etiqueta
de Sparrow), casar por título con exactamente una obra con petición activa,
y sus episodios (numeración oficial traducida a TMDB con el mapa de la obra)
tienen que existir en la BD y pertenecer a lo pedido. Lo dudoso no se toca.
Lo adoptado entra como ajeno (propia=False): Sparrow lo importa por hardlink
pero nunca lo quita del cliente ni borra sus datos.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from sparrow import eventos
from sparrow.catalogo import emparejar, parsear_release
from sparrow.indexadores.numeracion_obra import Numeracion, numeracion_de
from sparrow.models import Cliente, Descarga, Episodio, Fichero, Obra, Peticion, Temporada
from sparrow.models.peticiones import ESTADOS_ACTIVOS

from . import clientes
from .cliente import ETIQUETA, ETIQUETAS_PROPIAS, Torrent
from .importacion import EXT_VIDEO

log = logging.getLogger(__name__)


@dataclass
class _Alias:
    titulo: str
    normalizado: str
    origen: str
    pais: str | None = None


@dataclass
class _ObraVista:
    tipo: str
    titulo: str
    titulo_original: str
    anio: int | None
    alias: list = field(default_factory=list)


def _vista(o: Obra) -> _ObraVista:
    return _ObraVista(
        tipo=o.tipo, titulo=o.titulo, titulo_original=o.titulo_original or o.titulo, anio=o.anio,
        alias=[_Alias(a.titulo, a.titulo_normalizado, a.origen) for a in (o.alias or [])],
    )


@dataclass
class _Pendiente:
    obra: Obra
    temporadas: set[int]  # TMDB pedidas; vacío = todas las vigiladas
    episodios: set[tuple[int, int]]  # sueltos pedidos (TMDB); vacío = temporadas completas


async def _pendientes(s: AsyncSession) -> list[_Pendiente]:
    peticiones = (await s.execute(
        select(Peticion).where(Peticion.estado.in_(ESTADOS_ACTIVOS))
        .options(selectinload(Peticion.temporadas), selectinload(Peticion.episodios))
    )).scalars().all()
    if not peticiones:
        return []
    obras = {
        o.id: o for o in (await s.execute(
            select(Obra).where(Obra.id.in_({p.obra_id for p in peticiones}))
            .options(selectinload(Obra.alias))
        )).scalars()
    }
    salida: dict[int, _Pendiente] = {}
    for p in peticiones:
        obra = obras.get(p.obra_id)
        if obra is None:
            continue
        pend = salida.setdefault(obra.id, _Pendiente(obra, set(), set()))
        pend.temporadas |= {t.numero for t in p.temporadas}
        pend.episodios |= {(e.temporada, e.numero) for e in p.episodios}
    return list(salida.values())


def _pares_de_ficheros(t: Torrent, num: Numeracion) -> set[tuple[int, int]]:
    """Episodios TMDB que traen los ficheros del torrent, según su nombre."""
    pares: set[tuple[int, int]] = set()
    for f in t.ficheros or []:
        nombre = Path(f.get("nombre", "")).name
        if Path(nombre).suffix.lower() not in EXT_VIDEO:
            continue
        info = parsear_release(nombre)
        traducidos = num.episodios_tmdb(info)
        if traducidos:
            pares |= set(traducidos)
        elif not num.con_mapa and info.temporadas and info.episodios:
            pares |= {(temp, ep) for temp in info.temporadas for ep in info.episodios}
    return pares


async def _episodios_obra(s: AsyncSession, obra: Obra) -> dict[tuple[int, int], int]:
    filas = (await s.execute(
        select(Temporada.numero, Episodio.numero, Episodio.id)
        .join(Episodio, Episodio.temporada_id == Temporada.id)
        .where(Episodio.obra_id == obra.id)
    )).all()
    return {(t, e): eid for t, e, eid in filas}


async def adoptar_huerfanos(
    s: AsyncSession, cli: Cliente, torrents: list[Torrent]
) -> dict:
    """Adopta los torrents sin fila que casan inequívocamente con una petición
    activa. Devuelve {adoptadas, dudosas}. No hace commit: lo hace quien llama."""
    pendientes = await _pendientes(s)
    if not pendientes or not torrents:
        return {"adoptadas": 0, "dudosas": 0}
    conocidos = {
        h.lower() for h in (await s.execute(select(Descarga.hash))).scalars()
    }
    conf = clientes.ajustes_de(cli)
    adoptadas = dudosas = 0
    for t in torrents:
        if not t.hash or t.hash.lower() in conocidos:
            continue
        propia_etiqueta = any(e in t.etiquetas for e in ETIQUETAS_PROPIAS)
        if not propia_etiqueta and not conf.en_descargas(t.carpeta, propia=False):
            continue  # ajeno fuera de descargas: no se toca
        info = parsear_release(t.nombre)
        candidatos = []
        for pend in pendientes:
            obra = pend.obra
            if obra.tipo == "serie" and not info.es_serie:
                continue
            if obra.tipo == "pelicula" and info.es_serie:
                continue
            if info.anio and obra.anio and abs(info.anio - obra.anio) > 1:
                continue
            if emparejar(info, _vista(obra)).coincide:
                candidatos.append(pend)
        if not candidatos:
            continue
        if len(candidatos) > 1:
            dudosas += 1
            log.info("adopción dudosa (varias obras): %s", t.nombre)
            continue
        pend = candidatos[0]
        obra = pend.obra
        episodio_id = None
        if obra.tipo == "serie":
            num = await numeracion_de(s, obra)
            pares = _pares_de_ficheros(t, num)
            if not pares:
                traducidos = num.episodios_tmdb(info)
                if traducidos:
                    pares = set(traducidos)
                elif not num.con_mapa and info.temporadas and info.episodios:
                    pares = {(temp, ep) for temp in info.temporadas for ep in info.episodios}
            if not pares:
                dudosas += 1
                log.info("adopción dudosa (sin episodios inequívocos): %s", t.nombre)
                continue
            existentes = await _episodios_obra(s, obra)
            if not pares <= set(existentes):
                dudosas += 1
                log.info("adopción dudosa (episodios fuera de la BD): %s %s", t.nombre, sorted(pares))
                continue
            if pend.episodios and not pares <= pend.episodios:
                dudosas += 1
                continue
            if pend.temporadas and not {temp for temp, _ in pares} <= pend.temporadas:
                dudosas += 1
                continue
            con_fichero = set((await s.execute(
                select(Fichero.episodio_id).where(
                    Fichero.episodio_id.in_([existentes[p] for p in pares]))
            )).scalars())
            if len(con_fichero) >= len(pares):
                continue  # ya está todo en la biblioteca: nada que adoptar
            if len(pares) == 1:
                episodio_id = existentes[next(iter(pares))]
        else:
            ya = (await s.execute(
                select(Fichero.id).where(Fichero.obra_id == obra.id).limit(1)
            )).scalar_one_or_none()
            if ya is not None:
                continue
        fila = Descarga(
            hash=t.hash.lower(), obra_id=obra.id, episodio_id=episodio_id,
            cliente_id=cli.id, nombre=t.nombre,
            estado="encolada" if t.terminado else "descargando",
            carpeta=t.carpeta, progreso=t.progreso, ratio=t.ratio,
            segundos_seed=t.segundos_seed,
            etiqueta=ETIQUETA if propia_etiqueta else None,
            propia=False,
        )
        s.add(fila)
        await s.flush()
        conocidos.add(t.hash.lower())
        adoptadas += 1
        eventos.registrar(
            s, "descarga_adoptada",
            f"Adoptada descarga huérfana ya en {cli.nombre}: {t.nombre}",
            obra_id=obra.id, hash=t.hash.lower())
    return {"adoptadas": adoptadas, "dudosas": dudosas}
