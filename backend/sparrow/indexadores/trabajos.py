"""Trabajos de cola del módulo de indexadores (API.md §5)."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from sparrow import eventos
from sparrow.jobs import Contexto, ErrorDefinitivo, Reprogramar, periodico, trabajo
from sparrow.models import Descarga, Indexador, Obra, Peticion

from . import servicio
from .base import ErrorIndexador
from .gobernador import PresupuestoAgotado
from .huella import HuellaIncompleta
from .modelos import Origen
from .motor import procesar_obra


@trabajo("peticiones.procesar")
async def procesar(ctx: Contexto, payload: dict) -> dict | None:
    async with ctx.sesion() as s:
        p = await s.get(Peticion, int(payload["peticion_id"]))
        if p is None:
            raise ErrorDefinitivo("la petición no existe")
        if p.estado not in ("aprobada", "buscando", "descargando"):
            return {"omitida": p.estado}
        obra = (await s.execute(
            select(Obra).options(selectinload(Obra.alias)).where(Obra.id == p.obra_id)
        )).scalar_one()
        p.estado = "buscando" if p.estado == "aprobada" else p.estado
        await s.commit()

        r = await procesar_obra(s, obra, [t.numero for t in p.temporadas] or None, Origen.PETICION,
                                episodios={(e.temporada, e.numero) for e in p.episodios} or None)
        # Si el presupuesto cortó la pasada (grabs agotados a mitad, o consultas
        # agotadas sin resultado alternativo), lo avanzado se confirma y el
        # trabajo se reprograma para cuando se libere la ventana. La petición
        # queda en «buscando» aunque haya descargas en curso: en «descargando»
        # el seguimiento la daría por disponible al importarse lo parcial y el
        # resto de episodios no se buscaría nunca.
        reprogramar = bool(r["agotados"] and r["libre_desde"]
                           and (r.get("agotados_grab") or r["enviadas"] or not r["sin_resultado"]))
        if reprogramar:
            p.estado = "buscando"
            p.motivo = "Presupuesto de indexador agotado; se reintenta cuando se libere"
        elif r["enviadas"] or (not r["sin_resultado"] and (await s.execute(
                select(func.count()).select_from(Descarga).where(
                    Descarga.obra_id == obra.id,
                    Descarga.estado.in_(("encolada", "descargando", "sembrando"))))).scalar_one()):
            # Todo lo pedido está ya en curso (p. ej. lo grabó el RSS mientras
            # esta petición esperaba presupuesto): a «descargando» para que el
            # seguimiento la complete al importarse.
            p.estado = "descargando"
            p.motivo = None
        elif p.estado == "buscando":
            p.motivo = (f"Sin releases válidos: {r['rechazos']}; queda vigilada" if r.get("rechazos") else "No se encontró ningún release en los indexadores; queda vigilada")
        eventos.registrar(s, "peticion_procesada", f"Petición {p.id}: {r['enviadas']} enviadas",
                          obra_id=obra.id, **{k: v for k, v in r.items() if k != "libre_desde"})
        await s.commit()
        if reprogramar:
            raise PresupuestoAgotado(None, r["libre_desde"], "; ".join(r["agotados"]))
        r["libre_desde"] = r["libre_desde"].isoformat() if r["libre_desde"] else None
        return r


@trabajo("indexadores.probar", max_intentos=1)
async def probar(ctx: Contexto, payload: dict) -> dict | None:
    async with ctx.sesion() as s:
        idx = await s.get(Indexador, int(payload["indexador_id"]))
        if idx is None:
            raise ErrorDefinitivo("el indexador no existe")
        try:
            ad = await servicio.adaptador(s, idx)
        except (HuellaIncompleta, ValueError) as e:
            raise ErrorDefinitivo(str(e)) from e
        try:
            resumen = await ad.probar()
        except ErrorIndexador as e:
            eventos.registrar(s, "indexador_prueba", f"{idx.nombre}: {e}", nivel="error")
            await s.commit()
            raise ErrorDefinitivo(str(e)) from e
        finally:
            await ad.cliente.cerrar()
        eventos.registrar(s, "indexador_prueba", f"{idx.nombre}: {resumen}")
        await s.commit()
        return {"ok": True, "resumen": resumen}


@trabajo("indexadores.buscar_obra")
async def buscar_obra(ctx: Contexto, payload: dict) -> dict | None:
    """Búsqueda manual de una obra vigilada (desde la web o el planificador)."""
    async with ctx.sesion() as s:
        obra = (await s.execute(
            select(Obra).options(selectinload(Obra.alias)).where(Obra.id == int(payload["obra_id"]))
        )).scalar_one_or_none()
        if obra is None:
            raise ErrorDefinitivo("la obra no existe")
        r = await procesar_obra(s, obra, payload.get("temporadas"), Origen.MANUAL)
        await s.commit()
        if r["agotados"] and r["libre_desde"] and (r.get("agotados_grab") or not r["enviadas"]):
            raise Reprogramar(r["libre_desde"], "; ".join(r["agotados"]))
        r["libre_desde"] = r["libre_desde"].isoformat() if r["libre_desde"] else None
        return r



@periodico("indexadores.rss", cada_segundos=1800)
async def rss(ctx: Contexto, payload: dict) -> dict | None:
    """Lo último de cada indexador con RSS (cada 30 min).
    Los indexadores con RSS desactivado en su plantilla o perfil identificado/usuario no se tocan."""
    from .rss import ronda

    async with ctx.sesion() as s:
        r = await ronda(s)
        await s.commit()
        return r


@periodico("indexadores.estrenos", cada_segundos=6 * 3600)
async def estrenos(ctx: Contexto, payload: dict) -> dict | None:
    """Foto de estrenos para la portada: una consulta RSS por indexador
    activo cada 6 h. La portada lee la foto, nunca consulta al visitar."""
    from .estrenos import refrescar

    async with ctx.sesion() as s:
        r = await refrescar(s)
        await s.commit()
        return r
