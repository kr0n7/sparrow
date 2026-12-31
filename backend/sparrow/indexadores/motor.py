"""Buscar → decidir → enviar al cliente de descargas, para una obra (y temporada).

Gasto de presupuesto mínimo:
- Indexadores con ids (UNIT3D): 1 consulta por tmdbId (+ temporada).
- Indexadores por texto: título es-ES, luego original/alias (máx. `max_variantes`),
  y se para en cuanto una variante trae releases de la obra.
- Una temporada se busca una vez y de esos resultados se eligen pack o episodios.
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sparrow import ajustes_app, eventos
from sparrow.catalogo import emparejar, parsear_release
from sparrow.catalogo.emparejar import consultas_texto
from sparrow.decision.seleccion import Evaluacion, Objetivo, PerfilDecision, elegir, evaluar, info_desde
from sparrow.descargas import clientes, parcial
from sparrow.descargas.cliente import ETIQUETA, ErrorCliente
from sparrow.models import Descarga, Episodio, Fichero, Indexador, Obra, Perfil, Release, Temporada

from . import servicio
from .base import Adaptador, ErrorIndexador
from .gobernador import PresupuestoAgotado
from .huella import HuellaIncompleta
from .modelos import Consulta, Origen, ReleaseIndexador
from .numeracion_obra import Numeracion, numeracion_de

log = logging.getLogger(__name__)
ACTIVAS = ("encolada", "descargando", "sembrando", "importada")


# ---------- vistas ----------
@dataclass
class _Alias:
    titulo: str
    normalizado: str
    origen: str
    pais: str | None = None


@dataclass
class ObraVista:
    """ObraLike para sparrow.catalogo.emparejar a partir de la fila ORM."""

    tipo: str
    titulo: str
    titulo_original: str
    anio: int | None
    alias: list = field(default_factory=list)


def vista_obra(o: Obra) -> ObraVista:
    return ObraVista(
        tipo=o.tipo, titulo=o.titulo, titulo_original=o.titulo_original or o.titulo, anio=o.anio,
        alias=[_Alias(a.titulo, a.titulo_normalizado, a.origen) for a in (o.alias or [])],
    )


def perfil_decision(p: Perfil | None, tipo: str, limites: dict | None = None) -> PerfilDecision:
    defecto_mb = (limites or {}).get(tipo) or (100 if tipo == "pelicula" else 130)
    if p is None:
        return PerfilDecision(max_mb_minuto=defecto_mb)
    return PerfilDecision(
        calidades=list(p.calidades or ["any"]) or ["any"],
        max_mb_minuto=p.max_mb_minuto or defecto_mb,
        idioma_requerido=p.idioma_requerido,
        preferir_castellano=p.preferir_castellano,
    )


def categorias(idx: Indexador, ad: Adaptador, tipo: str) -> list[str]:
    propias = (idx.ajustes or {}).get("categorias", {})
    if tipo in propias:
        return [str(c) for c in propias[tipo]]
    p = getattr(ad, "p", None)
    return list(p.categorias.por_tipo.get(tipo, [])) if p else []


# ---------- búsqueda ----------
@dataclass
class Resultado:
    indexador: Indexador
    release: ReleaseIndexador


class _SinPresupuestoGrab(Exception):
    """Control de flujo interno: se agotaron los grabs a mitad de pasada.

    No es un error de la pasada: lo ya grabado vale y debe persistir; se para
    de grabar y el trabajo se reprograma para cuando se libere la ventana.
    Sin esto, PresupuestoAgotado escapaba de procesar_obra, la sesión hacía
    rollback de releases y descargas ya enviadas al cliente, y la siguiente
    pasada volvía a gastar grabs en lo mismo sin avanzar nunca (Ranma, dic 2026).
    """


class Buscador:
    """Mantiene los adaptadores abiertos durante un trabajo (búsqueda + grab)."""

    def __init__(self, s: AsyncSession, origen: Origen) -> None:
        self.s = s
        self.origen = origen
        self._adaptadores: dict[int, Adaptador] = {}
        self.agotados: list[PresupuestoAgotado] = []
        self.agotados_grab: list[PresupuestoAgotado] = []
        self.errores: list[str] = []

    async def adaptador(self, idx: Indexador) -> Adaptador:
        if idx.id not in self._adaptadores:
            self._adaptadores[idx.id] = await servicio.adaptador(self.s, idx)
        return self._adaptadores[idx.id]

    async def cerrar(self) -> None:
        for ad in self._adaptadores.values():
            await ad.cliente.cerrar()

    async def buscar(self, obra: Obra, temporada: int | None) -> list[Resultado]:
        vista = vista_obra(obra)
        ids = obra.ids_externos or {}
        salida: list[Resultado] = []
        for idx in await servicio.activos(self.s):
            try:
                ad = await self.adaptador(idx)
                cats = categorias(idx, ad, obra.tipo)
                if ad.admite_ids:
                    consultas = [Consulta(
                        tmdb_id=obra.tmdb_id, imdb_id=ids.get("imdb"), temporada=temporada,
                        categorias=cats, origen=self.origen,
                    )]
                else:
                    textos = consultas_texto(vista, max_variantes=int((idx.ajustes or {}).get("max_variantes", 2)))
                    consultas = [Consulta(texto=t, categorias=cats, origen=self.origen) for t in textos]
                for c in consultas:
                    res = await ad.buscar(c)
                    salida += [Resultado(idx, r) for r in res]
                    if any(emparejar(parsear_release(r.titulo), vista).coincide for r in res):
                        break
            except PresupuestoAgotado as e:
                self.agotados.append(e)
            except (ErrorIndexador, HuellaIncompleta, httpx.HTTPError, KeyError, ValueError) as e:
                self.errores.append(f"{idx.nombre}: {e}")
                eventos.registrar(self.s, "indexador_error", f"{idx.nombre}: {e}", nivel="aviso", obra_id=obra.id)
        return salida


# ---------- decisión ----------
def evaluar_todos(resultados: list[Resultado], obra: Obra, objetivo: Objetivo,
                  perfil: PerfilDecision, num: Numeracion | None = None) -> list[tuple[Resultado, Evaluacion, dict]]:
    """Con `num`, la temporada y los episodios del release se pasan a numeración TMDB antes de
    decidir («S03E06» de la boticaria = TMDB S01E54), y el parseo guardado va en TMDB."""
    vista = vista_obra(obra)
    out = []
    for r in resultados:
        original = parsear_release(r.release.titulo)
        emp = emparejar(original, vista)
        info = num.a_tmdb(original) if num is not None else original
        ev = evaluar(r.release, info_desde(info), emp.puntuacion if emp.coincide else 0.0, objetivo, perfil)
        if not emp.coincide and ev.rechazo and ev.rechazo.startswith("no coincide"):
            ev.rechazo = f"no coincide con la obra ({getattr(emp, 'motivo', '') or 'título'})"
        parseo = info.model_dump()
        if info is not original:
            parseo["_oficial"] = {"temporadas": original.temporadas, "episodios": original.episodios,
                                  "absoluto": original.episodio_absoluto}
        out.append((r, ev, parseo))
    return out


def prioridades_de(evaluados) -> dict[int, int]:
    """{indexador_id: prioridad} de los resultados evaluados, para elegir() con margen."""
    return {r.indexador.id: r.indexador.prioridad for r, _, _ in evaluados}


def resumen_rechazos(evaluados, limite_mb_minuto: float | None = None) -> str | None:
    """Resumen legible de por qué ningún release sirvió, sin repetir el mismo título."""
    vistos: dict[str, str] = {}
    for r, ev, _ in evaluados:
        if ev.rechazo and not ev.rechazo.startswith("no coincide"):
            vistos.setdefault(r.release.titulo, ev.rechazo)
    if not vistos:
        return None
    categorias = Counter(m.split(":", 1)[0] for m in vistos.values())
    partes = []
    for categoria, n in categorias.most_common():
        if categoria == "demasiado grande":
            valores = [int(m.group(1)) for m in (re.search(r"(\d+) MB/min", x) for x in vistos.values()) if m]
            detalle = f"el menor {min(valores)} MB/min" if valores else ""
            if limite_mb_minuto:
                detalle += f", límite {limite_mb_minuto:g}"
            partes.append(f"{n} demasiado grande{'s' if n != 1 else ''} ({detalle})")
        elif categoria == "sin seeders":
            partes.append(f"{n} sin seeders")
        else:
            partes.append(f"{n} {categoria}")
    total = len(vistos)
    return f"{total} release{'s' if total != 1 else ''} visto{'s' if total != 1 else ''}: " + ", ".join(partes)

async def guardar_releases(s: AsyncSession, obra: Obra, evaluados, episodio_id: int | None = None) -> dict[int, Release]:
    filas: dict[int, Release] = {}
    for r, ev, parseo in evaluados:
        if r.release.seed_minimo_segundos:
            parseo = {**parseo, "_seed_minimo": r.release.seed_minimo_segundos}
        fila = Release(
            indexador_id=r.indexador.id, obra_id=obra.id, episodio_id=episodio_id,
            titulo=r.release.titulo, guid=r.release.enlace_detalles or r.release.enlace_descarga,
            url_descarga=r.release.enlace_descarga, tamano=r.release.tamano, seeders=r.release.seeders,
            publicado=r.release.fecha, parseo=parseo, puntuacion=int(ev.puntuacion), rechazo=ev.rechazo,
        )
        s.add(fila)
        filas[id(ev)] = fila
    await s.flush()
    return filas


async def grab(s: AsyncSession, buscador: Buscador, r: Resultado, obra: Obra,
               release_fila: Release | None, episodio_id: int | None,
               objetivo: dict | None = None, num: Numeracion | None = None) -> Descarga | None:
    """Envía el release al cliente de descargas. Con `objetivo` (pack de respaldo)
    solo se descargan los ficheros de los episodios que faltan: con .torrent se
    añade pausado y se selecciona antes de reanudar; con magnet se deja correr
    para que baje los metadatos y se selecciona en cuanto se conocen."""
    ad = await buscador.adaptador(r.indexador)
    d = await ad.descargar(r.release, buscador.origen)
    cli = await clientes.por_defecto(s)
    carpeta, categoria = clientes.ajustes_de(cli).categoria(obra.tipo)
    etiquetas = [ETIQUETA] + ([categoria] if categoria else [])
    tr = clientes.abrir(cli)
    try:
        h, _dup = await tr.anadir(torrent=d.torrent, magnet=d.magnet, carpeta=carpeta,
                                  etiquetas=etiquetas, pausado=bool(objetivo and d.torrent))
        existente = (await s.execute(select(Descarga).where(Descarga.hash == h))).scalar_one_or_none()
        if existente:
            if objetivo and existente.estado == "fallida" and existente.propia:
                # El mismo pack ya se intentó y se quitó (sin ficheros que casaran o
                # error del cliente): se revive la fila y se reintenta la selección.
                existente.estado = "encolada"
                existente.objetivo = objetivo
                await s.flush()
                await _aplicar_objetivo(s, tr, existente, num)
            return existente
        # Duplicado: ya estaba en el cliente (añadido a mano o por el stack anterior). Se sigue para
        # saber cuándo está, pero es ajeno: nunca se quita, ni se borran sus datos, ni se
        # toca su selección de ficheros (por eso no lleva objetivo).
        fila = Descarga(
            hash=h, obra_id=obra.id, episodio_id=episodio_id, indexador_id=r.indexador.id,
            release_id=release_fila.id if release_fila else None, cliente_id=cli.id, nombre=r.release.titulo,
            estado="encolada", carpeta=None if _dup else carpeta, tamano=r.release.tamano,
            etiqueta=None if _dup else ETIQUETA, propia=not _dup,
            objetivo=objetivo if not _dup else None,
        )
        s.add(fila)
        await s.flush()
        eventos.registrar(s, "descarga_ajena" if _dup else "descarga_enviada",
                          f"{f'Ya estaba en {cli.nombre} (no se quitará)' if _dup else f'Enviado a {cli.nombre}'}: "
                          f"{r.release.titulo}", obra_id=obra.id, indexador=r.indexador.nombre, hash=h)
        if objetivo and not _dup:
            await _aplicar_objetivo(s, tr, fila, num)
        return fila
    finally:
        await tr.cerrar()


async def _aplicar_objetivo(s: AsyncSession, tr, fila: Descarga, num: Numeracion | None) -> None:
    """Selección de ficheros del pack de respaldo tras el grab. Si ningún fichero
    casa con los episodios que faltan, se quita el torrent borrando datos: nunca
    se descarga el pack entero. Si aún no se conocen los ficheros (magnet), el
    seguimiento lo reintenta cada 60 s."""
    objetivo = fila.objetivo or {}
    try:
        resultado = await parcial.aplicar_seleccion_esperando(
            tr, fila.hash, objetivo, parcial.parseador(num or Numeracion()))
    except ErrorCliente as e:
        eventos.registrar(s, "seleccion_parcial_error",
                          f"{fila.nombre}: no se pudo aplicar la selección de ficheros ({e}); "
                          "se reintentará en el seguimiento",
                          nivel="aviso", obra_id=fila.obra_id, hash=fila.hash)
        return
    if resultado == "aplicada":
        fila.objetivo = {**objetivo, "seleccion_aplicada": True}
        eventos.registrar(s, "seleccion_parcial",
                          f"Pack de respaldo: solo se descargan los episodios {objetivo['episodios']} "
                          f"de la temporada {objetivo['temporada']}: {fila.nombre}",
                          obra_id=fila.obra_id, hash=fila.hash)
    elif resultado == "sin_coincidencias":
        await tr.quitar(fila.hash, borrar_datos=True)
        fila.estado = "fallida"
        eventos.registrar(s, "descarga_fallida",
                          f"{fila.nombre}: ningún fichero del pack casa con los episodios "
                          f"{objetivo['episodios']} de la temporada {objetivo['temporada']}; "
                          "quitado sin descargar el pack entero",
                          nivel="error", obra_id=fila.obra_id, hash=fila.hash)


async def episodios_pendientes(s: AsyncSession, obra: Obra, temporada: int) -> list[Episodio]:
    hoy = date.today()
    q = (
        select(Episodio).join(Temporada, Episodio.temporada_id == Temporada.id)
        .where(Episodio.obra_id == obra.id, Temporada.numero == temporada, Episodio.vigilado.is_(True))
        .order_by(Episodio.numero)
    )
    eps = [e for e in (await s.execute(q)).scalars().all() if e.fecha_emision is None or e.fecha_emision <= hoy]
    if not eps:
        return []
    ids = [e.id for e in eps]
    con_fichero = set((await s.execute(select(Fichero.episodio_id).where(Fichero.episodio_id.in_(ids)))).scalars())
    en_curso = set((await s.execute(
        select(Descarga.episodio_id).where(Descarga.episodio_id.in_(ids), Descarga.estado.in_(ACTIVAS))
    )).scalars())
    # Los episodios objetivo de un pack de respaldo activo también están en curso
    # (su descarga no lleva episodio_id).
    objetivos = (await s.execute(
        select(Descarga.objetivo).where(Descarga.obra_id == obra.id, Descarga.estado.in_(ACTIVAS),
                                        Descarga.objetivo.is_not(None))
    )).scalars()
    cubiertos = {n for o in objetivos if o and o.get("temporada") == temporada
                 for n in o.get("episodios", [])}
    # Un release multi-episodio en curso («3x05-06» grabado para el E05) cubre
    # también el E06: sin esto se volvía a grabar el mismo torrent para el
    # episodio siguiente y se contaba como enviado otra vez. Las descargas ya
    # importadas no cubren: si el episodio no está en biblioteca, el
    # seguimiento lo reimporta desde disco o se busca de nuevo.
    parseos = (await s.execute(
        select(Release.parseo).join(Descarga, Descarga.release_id == Release.id)
        .where(Descarga.obra_id == obra.id,
               Descarga.estado.in_(("encolada", "descargando", "sembrando")))
    )).scalars()
    for p in parseos:
        p = p or {}
        if temporada in (p.get("temporadas") or []):
            cubiertos |= set(p.get("episodios") or [])
    return [e for e in eps if e.id not in con_fichero | en_curso and e.numero not in cubiertos]


async def episodios_en_packs(s: AsyncSession, obra: Obra) -> set[tuple[int, int]]:
    """Episodios TMDB que cubre algún pack activo (parseo ya en TMDB si la serie tiene mapa)."""
    filas = (await s.execute(
        select(Release.parseo, Descarga.objetivo).join(Descarga, Descarga.release_id == Release.id)
        .where(Descarga.obra_id == obra.id, Descarga.episodio_id.is_(None), Descarga.estado.in_(ACTIVAS))
    )).all()
    res: set[tuple[int, int]] = set()
    for p, objetivo in filas:
        p = p or {}
        if "_oficial" in p:
            res |= {(t, e) for t in p.get("temporadas", []) for e in p.get("episodios", [])}
        if objetivo:  # pack de respaldo: cubre solo sus episodios objetivo
            res |= {(objetivo["temporada"], e) for e in objetivo.get("episodios", [])}
    return res


async def temporada_en_curso(s: AsyncSession, obra: Obra, temporada: int) -> bool:
    """¿Hay ya un pack completo de esa temporada descargándose? Los packs de
    respaldo (objetivo parcial) no bloquean la temporada: solo cubren unos
    episodios y el resto se sigue buscando suelto."""
    filas = (await s.execute(
        select(Release.parseo).join(Descarga, Descarga.release_id == Release.id)
        .where(Descarga.obra_id == obra.id, Descarga.episodio_id.is_(None), Descarga.estado.in_(ACTIVAS),
               Descarga.objetivo.is_(None))
    )).scalars().all()
    return any(temporada in (p or {}).get("temporadas", []) for p in filas)


async def respaldo_en_curso(s: AsyncSession, obra: Obra, temporada: int) -> bool:
    """¿Hay ya un pack de respaldo activo para esa temporada?"""
    objetivos = (await s.execute(
        select(Descarga.objetivo).where(Descarga.obra_id == obra.id, Descarga.estado.in_(ACTIVAS),
                                        Descarga.objetivo.is_not(None))
    )).scalars()
    return any(o and o.get("temporada") == temporada for o in objetivos)


async def procesar_obra(s: AsyncSession, obra: Obra, temporadas: list[int] | None,
                        origen: Origen, episodios: set[tuple[int, int]] | None = None) -> dict:
    """`episodios` (temporada, número TMDB) limita las temporadas que aparecen en él a esos
    episodios; las demás de `temporadas` van completas. Devuelve {"enviadas": n, "sin_resultado": [...], "agotados": [...]}."""
    limites = await ajustes_app.leer(s, "decision.max_mb_minuto")
    perfil = perfil_decision(await s.get(Perfil, obra.perfil_id) if obra.perfil_id else None, obra.tipo, limites if isinstance(limites, dict) else None)
    duraciones = await ajustes_app.leer(s, "decision.duracion_defecto_min")
    buscador = Buscador(s, origen)
    enviadas, sin_resultado, evaluados_sin_resultado = 0, [], []

    async def intentar_grab(r, release_fila, episodio_id, objetivo=None, num=None):
        """Grab con presupuesto: si se agota, para la pasada sin perder lo hecho.

        Cada grab que sale se confirma en BD al momento: el torrent ya está en
        el cliente (efecto externo) y su fila no puede depender de que el resto
        de la pasada acabe bien.
        """
        try:
            d = await grab(s, buscador, r, obra, release_fila, episodio_id,
                           objetivo=objetivo, num=num)
        except PresupuestoAgotado as e:
            buscador.agotados.append(e)
            buscador.agotados_grab.append(e)
            raise _SinPresupuestoGrab from e
        if d is not None:
            await s.commit()
        return d

    try:
        if obra.tipo == "pelicula":
            ya = (await s.execute(select(Fichero.id).where(Fichero.obra_id == obra.id).limit(1))).first()
            activa = (await s.execute(select(Descarga.id).where(
                Descarga.obra_id == obra.id, Descarga.estado.in_(ACTIVAS)).limit(1))).first()
            if ya or activa:
                return {"enviadas": 0, "sin_resultado": [], "agotados": [], "agotados_grab": [],
                        "errores": [], "libre_desde": None, "nota": "ya en biblioteca o en curso"}
            obj = Objetivo("pelicula", anio=obra.anio, duracion_minutos=duraciones.get("pelicula"))
            res = await buscador.buscar(obra, None)
            evs = evaluar_todos(res, obra, obj, perfil)
            filas = await guardar_releases(s, obra, evs)
            mejor = elegir([ev for _, ev, _ in evs], prioridades_de(evs))
            if mejor:
                r = next(r for r, ev, _ in evs if ev is mejor)
                if await intentar_grab(r, filas.get(id(mejor)), None):
                    enviadas += 1
            else:
                sin_resultado.append("pelicula")
                evaluados_sin_resultado += evs
        else:
            if not temporadas:
                temporadas = sorted(set((await s.execute(
                    select(Temporada.numero).where(Temporada.obra_id == obra.id, Temporada.numero > 0,
                                                   Temporada.vigilada.is_(True))
                )).scalars()))
            num = await numeracion_de(s, obra)
            en_packs = await episodios_en_packs(s, obra) if num.con_mapa else set()
            for t in temporadas:
                pendientes = await episodios_pendientes(s, obra, t)
                if episodios and any(tt == t for tt, _ in episodios):  # temporada pedida a episodios
                    pendientes = [e for e in pendientes if (t, e.numero) in episodios]
                if num.con_mapa:
                    # La temporada TMDB puede ser varias oficiales (boticaria: T1 TMDB = T1-T3):
                    # se busca y se decide por temporada oficial, que es como publican los trackers.
                    pendientes = [e for e in pendientes if (t, e.numero) not in en_packs]
                    grupos: dict[int, list[Episodio]] = {}
                    for e in pendientes:
                        grupos.setdefault(num.oficial(t, e.numero)[0], []).append(e)
                    total_oficial: dict[int, int] = {}
                    for tt, ee in num.absolutos:
                        if tt == t:
                            o = num.oficial(tt, ee)[0]
                            total_oficial[o] = total_oficial.get(o, 0) + 1
                    tandas = [(o, eps, len(eps) == total_oficial.get(o, -1), total_oficial.get(o, len(eps)))
                              for o, eps in sorted(grupos.items())]
                elif not pendientes or await temporada_en_curso(s, obra, t):
                    continue
                else:
                    total_eps = len((await s.execute(
                        select(Episodio.id).join(Temporada, Episodio.temporada_id == Temporada.id)
                        .where(Episodio.obra_id == obra.id, Temporada.numero == t)
                    )).all())
                    tandas = [(t, pendientes, len(pendientes) == total_eps, total_eps)]
                respaldo_hecho = False  # un solo grab de pack de respaldo por temporada y pasada
                for consulta, eps, completa, total_temporada in tandas:
                    res = await buscador.buscar(obra, consulta)
                    # 1) pack si no hay nada de esa temporada todavía
                    if completa:
                        obj = Objetivo("serie", temporada=t,
                                       episodios=[e.numero for e in eps] if num.con_mapa else [],
                                       duracion_minutos=duraciones.get("episodio", 45),
                                       pack=True, episodios_temporada=total_temporada)
                        evs = evaluar_todos(res, obra, obj, perfil, num)
                        filas = await guardar_releases(s, obra, evs)
                        buscados = {e.numero for e in eps}
                        # Candidato pack: declarado, sin episodios parseados, o titulado
                        # con rango que cubre todos los pendientes («S02E01-E10»).
                        mejor = elegir([ev for _, ev, _ in evs
                                        if ev.info.es_pack or not ev.info.episodios
                                        or buscados <= set(ev.info.episodios)], prioridades_de(evs))
                        if mejor:
                            r = next(r for r, ev, _ in evs if ev is mejor)
                            if await intentar_grab(r, filas.get(id(mejor)), None):
                                enviadas += 1
                                continue
                    # 2) episodio a episodio con los mismos resultados (sin consultas nuevas)
                    sin: list[Episodio] = []
                    cubiertos_pasada: set[int] = set()
                    for ep in eps:
                        if ep.numero in cubiertos_pasada:
                            continue  # lo trae el release multi-episodio recién grabado
                        obj = Objetivo("serie", temporada=t, episodios=[ep.numero],
                                       duracion_minutos=duraciones.get("episodio", 45))
                        evs = [x for x in evaluar_todos(res, obra, obj, perfil, num) if not x[1].info.es_pack]
                        mejor = elegir([ev for _, ev, _ in evs], prioridades_de(evs))
                        if not mejor:
                            sin.append(ep)
                            continue
                        r, ev, parseo = next(x for x in evs if x[1] is mejor)
                        filas = await guardar_releases(s, obra, [(r, ev, parseo)], ep.id)
                        if await intentar_grab(r, filas.get(id(ev)), ep.id):
                            enviadas += 1
                            cubiertos_pasada |= set(parseo.get("episodios") or [])
                    # 3) pack de respaldo: lo que no salió suelto (p. ej. el último capítulo,
                    # que algunos indexadores solo publican dentro del megapack) se coge
                    # del mejor pack de la temporada descargando solo los ficheros que faltan.
                    if sin and not respaldo_hecho:
                        faltan = [e.numero for e in sin]
                        if num.con_mapa:
                            bloqueado = any((t, n) in en_packs for n in faltan)
                        else:
                            bloqueado = (await temporada_en_curso(s, obra, t)
                                         or await respaldo_en_curso(s, obra, t))
                        if not bloqueado:
                            obj = Objetivo("serie", temporada=t, episodios=faltan,
                                           duracion_minutos=duraciones.get("episodio", 45),
                                           pack=True, episodios_temporada=total_temporada)
                            evs = evaluar_todos(res, obra, obj, perfil, num)
                            mejor = elegir([ev for _, ev, _ in evs
                                            if ev.info.es_pack
                                            or (len(ev.info.episodios) >= 2
                                                and set(faltan) <= set(ev.info.episodios))],
                                           prioridades_de(evs))
                            if mejor:
                                r, ev, parseo = next(x for x in evs if x[1] is mejor)
                                filas = await guardar_releases(s, obra, [(r, ev, parseo)])
                                objetivo = {"temporada": t, "episodios": faltan,
                                            "seleccion_aplicada": False}
                                d = await intentar_grab(r, filas.get(id(ev)), None,
                                                        objetivo=objetivo, num=num)
                                if d is not None and d.estado != "fallida":
                                    enviadas += 1
                                    respaldo_hecho = True
                                    sin = []
                    for ep in sin:
                        ot, oe = num.oficial(t, ep.numero)
                        sin_resultado.append(f"S{ot:02d}E{oe:02d}")
    except _SinPresupuestoGrab:
        pass  # pasada parcial válida: lo grabado ya está confirmado en BD
    finally:
        await buscador.cerrar()
    return {
        "enviadas": enviadas,
        "sin_resultado": sin_resultado,
        "rechazos": resumen_rechazos(evaluados_sin_resultado, perfil.max_mb_minuto),
        "agotados": [e.motivo for e in buscador.agotados],
        "agotados_grab": [e.motivo for e in buscador.agotados_grab],
        "errores": buscador.errores,
        "libre_desde": min((e.libre_desde for e in buscador.agotados), default=None),
    }
