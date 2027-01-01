"""Estrenos recientes de los indexadores para la portada, con caché en BD.

Nunca se consulta un indexador por visita a inicio: un trabajo periódico
(cada 6 h) hace UNA consulta RSS por indexador activo, enriquece con TMDB
y guarda la foto en `sistema.ajuste`. La portada solo lee esa foto; si
caducó, encola el refresco y sirve la foto anterior mientras tanto.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sparrow import eventos
from sparrow.catalogo import parsear_release
from sparrow.catalogo.dependencias import cliente_tmdb
from sparrow.catalogo.modelos import ResultadoBusqueda
from sparrow.catalogo.servicio import Catalogo
from sparrow.models import Ajuste

from . import servicio
from .base import ErrorIndexador
from .gobernador import PresupuestoAgotado
from .huella import HuellaIncompleta
from .rss import usa_rss

CLAVE_AJUSTE = "estrenos.indexadores.v1"
TTL_SEGUNDOS = 6 * 3600
MAX_ITEMS = 30


def caducada(foto: dict | None, ahora: datetime | None = None) -> bool:
    if not foto or not foto.get("generado_en"):
        return True
    try:
        generado = datetime.fromisoformat(foto["generado_en"])
    except ValueError:
        return True
    return (ahora or datetime.now(UTC)) - generado > timedelta(seconds=TTL_SEGUNDOS)


def candidatos(resultados: list[tuple[str, object]]) -> list[dict]:
    """Deduplica releases por obra (tipo + título normalizado + año),
    quedándose con el más reciente, y ordena por fecha descendente."""
    por_obra: dict[tuple, dict] = {}
    for nombre_indexador, r in resultados:
        info = parsear_release(r.titulo)
        if not info.titulo:
            continue
        tipo = "serie" if info.es_serie else "pelicula"
        clave = (tipo, info.titulo_normalizado, info.anio)
        item = {
            "titulo": info.titulo,
            "anio": info.anio,
            "tipo": tipo,
            "indexador": nombre_indexador,
            "fecha": r.fecha,
            "tmdb_id": r.tmdb_id,
        }
        previo = por_obra.get(clave)
        if previo is None or (item["fecha"] or datetime.min.replace(tzinfo=UTC)) > (
            previo["fecha"] or datetime.min.replace(tzinfo=UTC)
        ):
            por_obra[clave] = item
    ordenados = sorted(
        por_obra.values(),
        key=lambda i: i["fecha"] or datetime.min.replace(tzinfo=UTC),
        reverse=True,
    )
    return ordenados[:MAX_ITEMS]


def sin_duplicados(items: list[dict]) -> list[dict]:
    """Una tarjeta por obra TMDB. Los sin coincidencia (tmdb_id 0) son
    releases distintos y se quedan todos: no comparten identidad."""
    vistos: set[tuple] = set()
    salida = []
    for i in items:
        if i.get("tmdb_id"):
            clave = (i.get("tipo"), i["tmdb_id"])
            if clave in vistos:
                continue
            vistos.add(clave)
        salida.append(i)
    return salida


async def _enriquecer(items: list[dict]) -> list[dict]:
    """Portada y ficha desde TMDB; sin coincidencia, tarjeta de búsqueda."""
    catalogo = Catalogo(cliente_tmdb())
    salida = []
    for item in items:
        base = ResultadoBusqueda(
            tmdb_id=item["tmdb_id"] or 0,
            tipo=item["tipo"],
            titulo=item["titulo"],
            titulo_original=item["titulo"],
            anio=item["anio"],
            indexador=item["indexador"],
            fecha_release=item["fecha"],
        )
        try:
            hallados = await catalogo.buscar(item["titulo"], item["tipo"], item["anio"], 5)
        except Exception:
            hallados = []
        elegido = next(
            (h for h in hallados if item["anio"] is None or h.anio == item["anio"]),
            hallados[0] if hallados else None,
        )
        if elegido is not None:
            elegido.indexador = item["indexador"]
            elegido.fecha_release = item["fecha"]
            salida.append(elegido.model_dump(mode="json"))
        else:
            salida.append(base.model_dump(mode="json"))
    return sin_duplicados(salida)


async def refrescar(s) -> dict:
    """Una consulta RSS por indexador activo; guarda la foto en BD."""
    resultados: list[tuple[str, object]] = []
    consultas = 0
    for idx in await servicio.activos(s):
        try:
            ad = await servicio.adaptador(s, idx)
            try:
                if not usa_rss(idx, ad):
                    continue
                consultas += 1
                resultados += [(idx.nombre, r) for r in await ad.rss()]
            finally:
                await ad.cliente.cerrar()
        except PresupuestoAgotado:
            continue
        except Exception as e:  # un indexador roto no tumba la foto entera
            eventos.registrar(s, "indexador_error", f"Estrenos {idx.nombre}: {e}", nivel="aviso")
    items = await _enriquecer(candidatos(resultados))
    foto = {"generado_en": datetime.now(UTC).isoformat(), "items": items}
    fila = await s.get(Ajuste, CLAVE_AJUSTE)
    if fila is None:
        s.add(Ajuste(clave=CLAVE_AJUSTE, valor=foto))
    else:
        fila.valor = foto
    return {"consultas": consultas, "releases": len(resultados), "items": len(items)}
