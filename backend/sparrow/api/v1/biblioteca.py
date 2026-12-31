"""Contrato único de biblioteca y eventos de Jellyfin.

Fuente única del ecosistema: Jellyfin identifica y manda en la biblioteca,
el disco guarda los ficheros, Sparrow guarda peticiones e importaciones y
expone aquí el contrato que lee cualquier otro componente: qué hay, qué
falta y cómo importar/sincronizar. Nadie más re-identifica por su cuenta.

Eventos: el plugin Webhook de Jellyfin llama a POST /webhooks/jellyfin
(cabecera X-Sparrow-Secret contra [jellyfin] webhook_secret en secretos) y
Sparrow encola una sincronización; el escaneo periódico de 6 h queda como
red de seguridad, no como mecanismo principal.
"""
from __future__ import annotations

import hmac
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sparrow import secretos
from sparrow.auth.deps import Actor, requiere
from sparrow.db import get_sesion
from sparrow.errores import ErrorApi, no_encontrado
from sparrow.jobs import encolar
from sparrow.models import Episodio, Fichero, Obra, Temporada, Trabajo

router = APIRouter(tags=["biblioteca"])


@router.get("/biblioteca/resumen")
async def resumen(_: Actor = Depends(requiere("lectura")), s: AsyncSession = Depends(get_sesion)):
    obras = (await s.execute(select(func.count()).select_from(Obra))).scalar_one()
    con_fichero = (await s.execute(
        select(func.count(func.distinct(Fichero.obra_id))))).scalar_one()
    ficheros = (await s.execute(select(func.count()).select_from(Fichero))).scalar_one()
    ultimo = (await s.execute(
        select(Trabajo).where(Trabajo.tipo == "biblioteca.escaneo",
                              Trabajo.estado.in_(("hecho", "terminado")))
        .order_by(Trabajo.id.desc()).limit(1))).scalar_one_or_none()
    return {"obras": obras, "en_biblioteca": con_fichero,
            "sin_fichero": obras - con_fichero, "ficheros": ficheros,
            "ultima_sincronizacion": ({"id": ultimo.id, "terminado": ultimo.terminado,
                                       "resultado": ultimo.resultado} if ultimo else None)}


@router.get("/biblioteca/obras")
async def obras(estado: str | None = None, tipo: str | None = None,
                _: Actor = Depends(requiere("lectura")), s: AsyncSession = Depends(get_sesion)):
    """Qué hay (en_biblioteca) y qué falta (sin_fichero), por TMDB."""
    conteo = (select(Fichero.obra_id, func.count().label("n"))
              .group_by(Fichero.obra_id).subquery())
    q = (select(Obra, func.coalesce(conteo.c.n, 0))
         .outerjoin(conteo, conteo.c.obra_id == Obra.id).order_by(Obra.titulo))
    if tipo:
        q = q.where(Obra.tipo == tipo)
    if estado == "en_biblioteca":
        q = q.where(conteo.c.n > 0)
    elif estado == "sin_fichero":
        q = q.where(conteo.c.n.is_(None))
    filas = (await s.execute(q)).all()
    return [{"tmdb_id": o.tmdb_id, "tipo": o.tipo, "titulo": o.titulo, "anio": o.anio,
             "vigilada": o.vigilada, "ficheros": n,
             "estado": "en_biblioteca" if n else "sin_fichero"} for o, n in filas]


@router.get("/biblioteca/obra/{tipo}/{tmdb_id}")
async def obra(tipo: str, tmdb_id: int,
               _: Actor = Depends(requiere("lectura")), s: AsyncSession = Depends(get_sesion)):
    o = (await s.execute(select(Obra).where(
        Obra.tipo == tipo, Obra.tmdb_id == tmdb_id))).scalar_one_or_none()
    if o is None:
        raise no_encontrado("obra")
    ficheros = (await s.execute(select(Fichero).where(
        Fichero.obra_id == o.id).order_by(Fichero.ruta))).scalars().all()
    salida = {"tmdb_id": o.tmdb_id, "tipo": o.tipo, "titulo": o.titulo, "anio": o.anio,
              "vigilada": o.vigilada,
              "estado": "en_biblioteca" if ficheros else "sin_fichero",
              "ficheros": [{"ruta": f.ruta, "calidad": f.calidad} for f in ficheros]}
    if tipo == "serie":
        con = {f.episodio_id for f in ficheros if f.episodio_id}
        eps = (await s.execute(
            select(Temporada.numero, Episodio)
            .join(Temporada, Episodio.temporada_id == Temporada.id)
            .where(Episodio.obra_id == o.id)
            .order_by(Temporada.numero, Episodio.numero))).all()
        salida["episodios"] = [
            {"temporada": t, "episodio": e.numero, "titulo": e.titulo,
             "estado": "en_biblioteca" if e.id in con else "sin_fichero"}
            for t, e in eps]
        salida["episodios_sin_fichero"] = sum(1 for e in salida["episodios"]
                                              if e["estado"] == "sin_fichero")
    return salida


@router.post("/biblioteca/sincronizar", status_code=202)
async def sincronizar(_: Actor = Depends(requiere("admin")), s: AsyncSession = Depends(get_sesion)):
    """Importar/sincronizar ahora: Jellyfin -> Sparrow + escaneo de disco."""
    tid = await encolar(s, "biblioteca.escaneo", {"origen": "api"},
                        clave_unica="biblioteca.escaneo:manual")
    return {"trabajo_id": tid}


@router.post("/webhooks/jellyfin", status_code=202)
async def webhook_jellyfin(request: Request,
                           x_sparrow_secret: str | None = Header(None),
                           s: AsyncSession = Depends(get_sesion)):
    try:
        esperado = str(secretos.secreto("jellyfin.webhook_secret"))
    except KeyError:
        raise ErrorApi(503, "webhook sin configurar", "webhook_sin_configurar") from None
    if not x_sparrow_secret or not hmac.compare_digest(x_sparrow_secret, esperado):
        raise ErrorApi(401, "secreto de webhook no válido", "webhook_secreto")
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    evento = payload.get("NotificationType") or payload.get("notification_type") or "desconocido"
    # Debounce: una ráfaga de ItemAdded encola una sola sincronización.
    tid = await encolar(s, "biblioteca.escaneo",
                        {"origen": "webhook-jellyfin", "evento": evento,
                         "item_id": payload.get("ItemId")},
                        clave_unica="biblioteca.escaneo:webhook",
                        programado_para=datetime.now(UTC) + timedelta(seconds=30))
    return {"trabajo_id": tid, "evento": evento}
