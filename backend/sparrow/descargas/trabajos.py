"""Trabajos de descargas: seguimiento en el cliente de descargas, importación y subtítulos."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select, update

from sparrow import ajustes_app, eventos
from sparrow.catalogo import parsear_release
from sparrow.jobs import Contexto, ErrorDefinitivo, encolar, periodico, trabajo
from sparrow.models import Cliente, Descarga, Episodio, Evento, Indexador, Fichero, Obra, Peticion, Release, Subtitulo, Temporada, Trabajo
from sparrow.secretos import secreto
from sparrow.indexadores.numeracion_obra import Numeracion, numeracion_de

from . import plex
from .importacion import (
    DestinoObra, ErrorImportacion, carpeta_existente, ficheros_video, importar, raiz_por_defecto,
)
from .seed import ReglaSeed
from .seguimiento import ACTIVOS, Paso, siguiente_paso
from . import adopcion, clientes, parcial
from .cliente import ErrorCliente

log = logging.getLogger(__name__)

# Referencias a los avisos en vuelo: sin ellas, el recolector podría
# cancelarlos a mitad (las tareas de asyncio solo se referencian débilmente).
_tareas_aviso: set[asyncio.Task] = set()

# La reconciliación de huérfanos lista todos los torrents del cliente: no hace
# falta en cada pasada de 60 s. Primera pasada tras arrancar, inmediata.
ADOPCION_CADA_SEGUNDOS = 300
_ultima_adopcion: dict[int, float] = {}


def calidad_de(parseo: dict) -> str:
    fuente = {"bdremux": "Remux", "bluray": "Bluray", "webdl": "WEBDL", "webrip": "WEBRip",
              "hdtv": "HDTV", "microhd": "MicroHD", "dvdrip": "DVD", "dvd": "DVD"}.get(parseo.get("fuente") or "", "")
    res = f"{parseo['resolucion']}p" if parseo.get("resolucion") else ""
    return "-".join(x for x in (fuente, res) if x)


async def _adoptar_huerfanos(s, cambios: dict, errores: list[str]) -> None:
    """Reconciliación: torrents ya en el cliente sin fila en BD que casan con
    una petición activa (grab cuyo registro se perdió, añadido a mano...).
    Sin esto el seguimiento no los ve, no se importan y la petición re-graba
    lo mismo quemando cupo."""
    hay_peticiones = (await s.execute(
        select(func.count()).select_from(Peticion)
        .where(Peticion.estado.in_(("pendiente", "aprobada", "buscando", "descargando")))
    )).scalar_one()
    if not hay_peticiones:
        return
    ahora = time.monotonic()
    for cli in await clientes.activos(s):
        if ahora - _ultima_adopcion.get(cli.id, -ADOPCION_CADA_SEGUNDOS) < ADOPCION_CADA_SEGUNDOS:
            continue
        _ultima_adopcion[cli.id] = ahora
        tr = clientes.abrir(cli)
        try:
            resultado = await adopcion.adoptar_huerfanos(s, cli, await tr.torrents(None))
            cambios["adoptadas"] += resultado["adoptadas"]
            cambios["dudosas"] += resultado["dudosas"]
        except ErrorCliente as e:
            errores.append(f"{cli.nombre} (adopción): {e}")
        finally:
            await tr.cerrar()


@periodico("descargas.seguimiento", cada_segundos=60)
async def seguimiento(ctx: Contexto, payload: dict) -> dict | None:
    async with ctx.sesion() as s:
        cambios = {"importadas": 0, "quitadas": 0, "fallidas": 0, "adoptadas": 0, "dudosas": 0}
        errores = []
        await _adoptar_huerfanos(s, cambios, errores)
        activas = (await s.execute(select(Descarga).where(Descarga.estado.in_(ACTIVOS)))).scalars().all()
        # Agrupadas por cliente; las que no tienen cliente son del cliente por defecto.
        defecto = None
        grupos: dict[int, list[Descarga]] = {}
        for d in activas:
            cid = d.cliente_id
            if cid is None:
                try:
                    defecto = defecto or await clientes.por_defecto(s)
                except ErrorCliente as e:
                    raise ErrorDefinitivo(str(e)) from e
                cid = d.cliente_id = defecto.id
            grupos.setdefault(cid, []).append(d)
        errores_seguimiento = 0
        for cid, lista in grupos.items():
            cli = await s.get(Cliente, cid)
            try:
                await _seguir_cliente(s, cli, lista, cambios)
            except ErrorCliente as e:
                errores_seguimiento += 1
                errores.append(f"{cli.nombre}: {e}")
        completadas = await _peticiones_disponibles(s)
        aviso_ha = None
        if completadas and await ajustes_app.leer(s, "avisos.ha_activo"):
            aviso_ha = str(await ajustes_app.leer(s, "avisos.ha_url"))
        await s.commit()
        if aviso_ha:
            # Dispara y olvida: el aviso nunca bloquea ni rompe el seguimiento.
            from sparrow import avisos

            for titulo, tipo in completadas:
                tarea = asyncio.create_task(avisos.avisar_peticion_completada(titulo, tipo, aviso_ha))
                _tareas_aviso.add(tarea)
                tarea.add_done_callback(_tareas_aviso.discard)
        if grupos and errores_seguimiento == len(grupos):
            raise ErrorDefinitivo("; ".join(errores))
        return {**cambios, **({"errores": errores} if errores else {})}


async def _seguir_cliente(s, cli: Cliente, activas: list[Descarga], cambios: dict) -> None:
    conf = clientes.ajustes_de(cli)
    tr = clientes.abrir(cli)
    try:
        torrents = {t.hash: t for t in await tr.torrents([d.hash for d in activas])}
        regla = ReglaSeed(**(await ajustes_app.leer(s, "seed.regla")))
        quitar = bool(await ajustes_app.leer(s, "descargas.quitar_tras_seed"))
        for d in activas:
            t = torrents.get(d.hash.lower())
            release = await s.get(Release, d.release_id) if d.release_id else None
            seed_min = (release.parseo or {}).get("_seed_minimo") if release else None
            regla_d = regla
            if d.indexador_id:
                idx = await s.get(Indexador, d.indexador_id)
                ratio = (idx.ajustes or {}).get("seed_ratio") if idx else None
                if ratio is not None:  # seedRatio propio del indexador
                    regla_d = ReglaSeed(float(ratio), regla.segundos_minimos, regla.basta_una)
            paso = siguiente_paso(d.estado, t, regla_d, seed_min, quitar, propia=d.propia)
            if t:
                d.progreso, d.ratio, d.segundos_seed = t.progreso, t.ratio, t.segundos_seed
                d.carpeta = t.carpeta
            # Pack de respaldo con la selección de ficheros aún sin aplicar (magnet
            # que tardó en dar los metadatos): se reintenta en cada pasada. Lo ajeno
            # (propia=False) nunca se toca.
            if (t and d.propia and d.objetivo and not d.objetivo.get("seleccion_aplicada")
                    and d.estado in ("encolada", "descargando", "sembrando")):
                if await _aplicar_seleccion_pendiente(s, tr, d, cambios):
                    continue
            # Descarga ya importada pero con episodios del release sin fichero en
            # biblioteca (p. ej. un «3x05-06» grabado para el E05 que solo importó
            # ese episodio): se reimporta desde disco, sin volver a los indexadores.
            if (t and t.terminado and d.estado == "importada" and d.propia
                    and conf.en_descargas(t.carpeta, d.propia)
                    and await _faltan_episodios_en_disco(s, d, t, release, conf)):
                try:
                    await _importar(s, d, t, release, conf)
                    cambios["importadas"] += 1
                except (ErrorImportacion, OSError) as e:
                    eventos.registrar(s, "importacion_manual", f"{d.nombre}: {e}",
                                      nivel="aviso", obra_id=d.obra_id)
                continue
            if paso.accion == "importar":
                try:
                    if not d.propia and not conf.en_descargas(t.carpeta, d.propia):
                        await _registrar_en_sitio(s, d, t, conf)  # ya está en la biblioteca: no se enlaza
                    else:
                        await _importar(s, d, t, release, conf)
                    d.estado = "importada"
                    cambios["importadas"] += 1
                except (ErrorImportacion, OSError) as e:
                    d.estado = "sembrando"
                    eventos.registrar(s, "importacion_manual", f"{d.nombre}: {e}", nivel="aviso", obra_id=d.obra_id)
                continue
            if paso.accion == "quitar" and not d.propia:  # defensa: lo ajeno no se toca nunca
                paso = Paso("importada", progreso=1.0)
            if paso.accion == "quitar":
                # Solo se borran los datos si están dentro de una carpeta de descarga y todos los
                # vídeos tienen hardlink en la biblioteca; si no, se quita el torrent y se dejan.
                borrar = conf.en_descargas(t.carpeta, d.propia) and await _todo_importado(s, d, t, conf)
                await tr.quitar(d.hash, borrar_datos=borrar)
                if not borrar:
                    eventos.registrar(s, "seed_cumplido_con_restos",
                                      f"{d.nombre}: quitado de {cli.nombre} sin borrar datos (vídeos sin importar)",
                                      nivel="aviso", obra_id=d.obra_id)
                cambios["quitadas"] += 1
            if paso.estado == "fallida" and d.estado != "fallida":
                cambios["fallidas"] += 1
                eventos.registrar(s, "descarga_fallida", f"{d.nombre}: {paso.motivo}", nivel="error", obra_id=d.obra_id)
            d.estado = paso.estado
    finally:
        await tr.cerrar()


async def _aplicar_seleccion_pendiente(s, tr, d: Descarga, cambios: dict) -> bool:
    """Aplica la selección de ficheros de un pack de respaldo. True si la descarga
    quedó fallida y quitada (ningún fichero casa con los episodios objetivo: no
    se descarga el pack entero)."""
    obra = await s.get(Obra, d.obra_id) if d.obra_id else None
    num = await numeracion_de(s, obra) if obra else None
    try:
        resultado = await parcial.aplicar_seleccion(
            tr, d.hash, d.objetivo, parcial.parseador(num or Numeracion()))
    except ErrorCliente as e:
        eventos.registrar(s, "seleccion_parcial_error",
                          f"{d.nombre}: no se pudo aplicar la selección de ficheros ({e}); "
                          "se reintentará en la próxima pasada",
                          nivel="aviso", obra_id=d.obra_id, hash=d.hash)
        return False
    if resultado == "aplicada":
        d.objetivo = {**d.objetivo, "seleccion_aplicada": True}
        eventos.registrar(s, "seleccion_parcial",
                          f"Pack de respaldo: solo se descargan los episodios {d.objetivo['episodios']} "
                          f"de la temporada {d.objetivo['temporada']}: {d.nombre}",
                          obra_id=d.obra_id, hash=d.hash)
        return False
    if resultado == "sin_coincidencias":
        await tr.quitar(d.hash, borrar_datos=True)
        d.estado = "fallida"
        cambios["fallidas"] += 1
        eventos.registrar(s, "descarga_fallida",
                          f"{d.nombre}: ningún fichero del pack casa con los episodios "
                          f"{d.objetivo['episodios']} de la temporada {d.objetivo['temporada']}; "
                          "quitado sin descargar el pack entero",
                          nivel="error", obra_id=d.obra_id, hash=d.hash)
        return True
    return False  # sin_ficheros: a la próxima pasada


async def _registrar_en_sitio(s, d: Descarga, t, mapeo: clientes.AjustesCliente) -> None:
    """Torrent ajeno fuera de downloads (p. ej. sembrando desde la biblioteca): sus vídeos
    se registran como ficheros de la obra donde están, sin hardlinks ni movimientos."""
    if not d.obra_id:
        raise ErrorImportacion("descarga sin obra")
    for v in ficheros_video(mapeo.a_local(t.carpeta) / t.nombre):
        if (await s.execute(select(Fichero.id).where(Fichero.ruta == str(v)))).scalar_one_or_none():
            continue
        st = v.stat()
        s.add(Fichero(obra_id=d.obra_id, episodio_id=d.episodio_id, descarga_id=d.id, ruta=str(v),
                      tamano=st.st_size, dispositivo=st.st_dev, inodo=st.st_ino))
    eventos.registrar(s, "descarga_ajena", f"{d.nombre}: ya estaba en el cliente fuera de las descargas; "
                      "registrada en su sitio", obra_id=d.obra_id)


async def _todo_importado(s, d: Descarga, t, mapeo: clientes.AjustesCliente) -> bool:
    """True si cada vídeo del torrent comparte inodo con un fichero importado de esta descarga.
    Con objetivo parcial solo cuentan los vídeos de los episodios objetivo: el resto
    del pack no se descargó (puede haber placeholders en disco) y no debe bloquear
    el borrado de datos tras el seed."""
    carpeta = mapeo.a_local(t.carpeta) / t.nombre
    try:
        videos = ficheros_video(carpeta)
        if d.objetivo:
            obra = await s.get(Obra, d.obra_id) if d.obra_id else None
            num = await numeracion_de(s, obra) if obra else Numeracion()
            parsear = parcial.parseador(num)
            buscados = set(d.objetivo.get("episodios", []))
            videos = [v for v in videos
                      if (info := parsear(v.name))
                      and (not info.temporadas or d.objetivo["temporada"] in info.temporadas)
                      and (buscados & set(info.episodios)
                           or (not info.episodios and info.episodio_absoluto in buscados))]
        inodos_torrent = {(v.stat().st_dev, v.stat().st_ino) for v in videos}
    except OSError:
        return False
    importados = set((await s.execute(
        select(Fichero.dispositivo, Fichero.inodo).where(Fichero.descarga_id == d.id)
    )).all())
    return bool(inodos_torrent) and inodos_torrent <= {(a, b) for a, b in importados}


def _episodios_release(parseo: dict) -> tuple[int | None, list[int]]:
    """Temporada y episodios (TMDB) que declara un release: «3x05-06» -> (3, [5, 6])."""
    temporadas = parseo.get("temporadas") or []
    episodios = parseo.get("episodios") or []
    if len(temporadas) == 1 and episodios:
        return temporadas[0], list(episodios)
    return None, []


async def _faltan_episodios_en_disco(s, d: Descarga, t, release: Release | None,
                                     mapeo: clientes.AjustesCliente) -> bool:
    """True si el release declara episodios sin fichero en biblioteca y esos
    episodios están como fichero en la carpeta de la descarga (reimportables
    sin gastar consultas ni grabs en los indexadores)."""
    if not d.obra_id or d.objetivo:
        return False
    obra = await s.get(Obra, d.obra_id)
    if obra is None or obra.tipo != "serie":
        return False
    parseo = (release.parseo if release else None) or parsear_release(d.nombre).model_dump()
    temporada, episodios = _episodios_release(parseo)
    if temporada is None or len(episodios) < 2:
        return False
    en_biblioteca = set((await s.execute(
        select(Episodio.numero)
        .join(Temporada, Episodio.temporada_id == Temporada.id)
        .join(Fichero, Fichero.episodio_id == Episodio.id)
        .where(Episodio.obra_id == obra.id, Temporada.numero == temporada)
    )).scalars())
    faltan = set(episodios) - en_biblioteca
    if not faltan:
        return False
    num = await numeracion_de(s, obra)
    try:
        videos = ficheros_video(mapeo.a_local(t.carpeta) / t.nombre)
    except OSError:
        return False
    for v in videos:
        info = num.a_tmdb(parsear_release(v.name))
        if temporada in info.temporadas and faltan & set(info.episodios):
            return True
    return False


async def _importar(s, d: Descarga, t, release: Release | None, mapeo: clientes.AjustesCliente) -> None:
    obra = await s.get(Obra, d.obra_id) if d.obra_id else None
    if obra is None:
        raise ErrorImportacion("descarga sin obra")
    raices = await ajustes_app.leer(s, "importacion.raices")
    formatos = await ajustes_app.leer(s, "importacion.formatos")
    parseo = (release.parseo if release else None) or parsear_release(d.nombre).model_dump()
    num = await numeracion_de(s, obra)
    temporada, episodios = None, []
    if d.objetivo:
        # Pack de respaldo: solo se importan los episodios que faltaban (así tampoco
        # se enlazan placeholders de los ficheros no descargados).
        temporada, episodios = d.objetivo["temporada"], list(d.objetivo.get("episodios", []))
    elif obra.tipo == "serie" and len(_episodios_release(parseo)[1]) >= 2:
        # Release multi-episodio («3x05-06») grabado para uno de sus episodios:
        # se importan todos los que trae, no solo el que motivó el grab. Sin
        # esto el resto quedaba en downloads y la petición se daba por
        # disponible parcial, duplicándose al pedir de nuevo.
        temporada, episodios = _episodios_release(parseo)
    elif d.episodio_id:
        ep = await s.get(Episodio, d.episodio_id)
        temp = await s.get(Temporada, ep.temporada_id)
        temporada, episodios = temp.numero, [ep.numero]
    elif parseo.get("temporadas"):
        # El parseo de un release guardado ya va en TMDB; el de una descarga
        # adoptada sale del nombre del torrent, en numeración oficial del
        # tracker («S02» pack = TMDB S01E13-24). Sin traducir, importar()
        # descartaría todos los ficheros por temporada distinta.
        temporadas = parseo["temporadas"] if release else num.a_tmdb(parsear_release(d.nombre)).temporadas
        temporada = temporadas[0] if len(temporadas) == 1 else None
    raiz = obra.raiz or raiz_por_defecto(raices, obra.tipo, obra.anime, obra.infantil)
    rutas = list((await s.execute(select(Fichero.ruta).where(Fichero.obra_id == obra.id))).scalars())
    destino = DestinoObra(obra.tipo, raiz, obra.titulo, obra.anio, obra.tmdb_id,
                          temporada, episodios, carpeta_existente(raiz, rutas))
    carpeta = mapeo.a_local(t.carpeta) / t.nombre

    def parsear(nombre: str):
        info = num.a_tmdb(parsear_release(nombre)) if obra.tipo == "serie" else parsear_release(nombre)
        return info.temporadas, info.episodios

    # En packs (completo o de respaldo) un episodio que ya está en la biblioteca se
    # omite; en episodio suelto se mantiene el error de siempre.
    es_pack = obra.tipo == "serie" and (not d.episodio_id or len(episodios) >= 2)
    hechos = importar(carpeta, destino, calidad_de(parseo), parsear, formatos,
                      oficial=num.oficial if num.con_mapa else None,
                      omitir_existentes=es_pack)
    secciones = {}
    plex_cfg = await ajustes_app.leer(s, "plex")
    for h in hechos:
        if h.omitido:
            continue  # ya estaba en la biblioteca: su Fichero ya existe o es de otra descarga
        episodio_id = d.episodio_id
        if obra.tipo == "serie" and h.episodio is not None:
            episodio_id = (await s.execute(
                select(Episodio.id).join(Temporada, Episodio.temporada_id == Temporada.id)
                .where(Episodio.obra_id == obra.id, Temporada.numero == h.temporada, Episodio.numero == h.episodio)
            )).scalar_one_or_none()
        existe = (await s.execute(select(Fichero).where(Fichero.ruta == str(h.destino)))).scalar_one_or_none()
        if existe is None:
            f = Fichero(obra_id=obra.id, episodio_id=episodio_id, descarga_id=d.id, ruta=str(h.destino),
                        tamano=h.tamano, calidad=calidad_de(parseo), dispositivo=h.dispositivo, inodo=h.inodo)
            s.add(f)
            await s.flush()
            await encolar(s, "subtitulos.buscar", {"fichero_id": f.id}, clave_unica=f"subs:{f.id}", commit=False)
        secciones[str(h.destino.parent)] = True
    eventos.registrar(s, "importada",
                      f"Importado: {d.nombre} ({sum(1 for h in hechos if not h.omitido)} ficheros)",
                      obra_id=obra.id)
    if plex_cfg and plex_cfg.get("url"):
        seccion = (plex_cfg.get("secciones") or {}).get(obra.tipo)
        if seccion:
            for carpeta_dest in secciones:
                try:
                    await plex.refrescar(plex_cfg["url"], str(secreto("plex.token")), int(seccion),
                                        plex.ruta_para_plex(carpeta_dest, plex_cfg.get("rutas")))
                except Exception as e:  # Plex caído no bloquea la importación
                    eventos.registrar(s, "plex_error", f"Plex: {e}", nivel="aviso", obra_id=obra.id)


async def _peticion_completa(s, p: Peticion, obra: Obra | None) -> bool:
    """True si todo lo pedido ya está en la biblioteca (para cerrar una petición
    en 'buscando' que se completó por adopción o ya estaba descargada)."""
    if obra is None:
        return False
    if obra.tipo == "pelicula":
        return (await s.execute(select(func.count()).select_from(Fichero).where(
            Fichero.obra_id == obra.id))).scalar_one() > 0
    if p.episodios:
        pedidos = {(e.temporada, e.numero) for e in p.episodios}
    else:
        temporadas = [t.numero for t in p.temporadas]
        q = (select(Temporada.numero, Episodio.numero)
             .join(Episodio, Episodio.temporada_id == Temporada.id)
             .where(Episodio.obra_id == obra.id, Episodio.vigilado.is_(True),
                    (Episodio.fecha_emision.is_(None))
                    | (Episodio.fecha_emision <= datetime.now(UTC).date())))
        if temporadas:
            q = q.where(Temporada.numero.in_(temporadas))
        else:
            q = q.where(Temporada.vigilada.is_(True))
        pedidos = set((await s.execute(q)).all())
    if not pedidos:
        # Nada emitido y vigilado que pedir (temporada futura o episodios sin
        # vigilar): completa solo si ya hay algo en biblioteca.
        return (await s.execute(select(func.count()).select_from(Fichero).where(
            Fichero.obra_id == obra.id))).scalar_one() > 0
    en_biblioteca = set((await s.execute(
        select(Temporada.numero, Episodio.numero)
        .join(Episodio, Episodio.temporada_id == Temporada.id)
        .join(Fichero, Fichero.episodio_id == Episodio.id)
        .where(Episodio.obra_id == obra.id)
    )).all())
    return pedidos <= en_biblioteca


async def _peticiones_disponibles(s) -> list[tuple[str, str]]:
    """Una petición en 'descargando' pasa a 'disponible' cuando no le queda nada activo;
    una en 'buscando', cuando todo lo pedido ya está en la biblioteca (adopción de
    huérfanos o descarga que ya existía). Devuelve (título, tipo) de las completadas."""
    peticiones = (await s.execute(
        select(Peticion).where(Peticion.estado.in_(("descargando", "buscando")))
    )).scalars().all()
    completadas: list[tuple[str, str]] = []
    for p in peticiones:
        activas = (await s.execute(select(func.count()).select_from(Descarga).where(
            Descarga.obra_id == p.obra_id, Descarga.estado.in_(("encolada", "descargando", "sembrando"))
        ))).scalar_one()
        if activas:
            continue
        obra = await s.get(Obra, p.obra_id)
        completa = await _peticion_completa(s, p, obra)
        if not completa and p.estado == "descargando":
            # Descargó algo pero falta parte de lo pedido: no es «disponible»,
            # vuelve a buscando y queda vigilada para los episodios que faltan.
            p.estado = "buscando"
            p.motivo = "Parcial: faltan episodios por conseguir; queda vigilada"
        if completa:
            p.estado = "disponible"
            p.motivo = None
            eventos.registrar(s, "disponible", f"Disponible: petición {p.id}", obra_id=p.obra_id)
            completadas.append((obra.titulo, obra.tipo) if obra else (f"Obra {p.obra_id}", "pelicula"))
    return completadas


# ---------------- subtítulos ----------------
@trabajo("subtitulos.buscar", max_intentos=1)
async def subtitulos(ctx: Contexto, payload: dict) -> dict | None:
    from sparrow.subtitulos.buscador import ESPERAS, ProveedorSubliminal, buscar_y_guardar, proxima_espera
    from sparrow.subtitulos.sondeo import necesita_subtitulos, sondear

    async with ctx.sesion() as s:
        f = await s.get(Fichero, int(payload["fichero_id"]))
        if f is None:
            return {"omitido": "fichero borrado"}
        video = Path(f.ruta)
        sondeo = await sondear(video)
        f.duracion_seg = sondeo.duracion_seg
        f.audio = [p.idioma for p in sondeo.audio if p.idioma]
        f.subs = [p.idioma for p in sondeo.subs_internos if p.idioma]
        if not necesita_subtitulos(sondeo):
            await s.commit()
            return {"necesita": False}
        obra = await s.get(Obra, f.obra_id)
        temporada = episodio = None
        if f.episodio_id:
            ep = await s.get(Episodio, f.episodio_id)
            temporada, episodio = (await s.get(Temporada, ep.temporada_id)).numero, ep.numero
        proveedores = []
        for nombre in await ajustes_app.leer(s, "subtitulos.proveedores"):
            config = {}
            if nombre == "opensubtitlescom":
                try:
                    config = {"username": str(secreto("opensubtitles.usuario")),
                              "password": str(secreto("opensubtitles.password"))}
                except KeyError:
                    continue
            proveedores.append(ProveedorSubliminal(nombre, config))

        async def contar(proveedor: str, desde: datetime) -> int:
            return (await s.execute(select(func.count()).select_from(Subtitulo).where(
                Subtitulo.proveedor == proveedor, Subtitulo.creado > desde))).scalar_one()

        ahora = datetime.now(UTC)
        fallos: list[str] = []
        hallado = await buscar_y_guardar(video, obra.titulo, obra.anio, temporada, episodio,
                                         proveedores, contar, ahora, fallos=fallos)
        if fallos:
            eventos.registrar(
                s, "subtitulos_proveedores_fallidos",
                f"{obra.titulo}: fallaron proveedores de subtítulos: {'; '.join(fallos)}",
                nivel="aviso", obra_id=obra.id, fichero_id=f.id, fallos=fallos)
        if hallado:
            ruta, cand = hallado
            s.add(Subtitulo(fichero_id=f.id, idioma="es", tipo="externo", proveedor=cand.proveedor,
                            puntuacion=cand.puntuacion, ruta=str(ruta)))
            eventos.registrar(
                s, "subtitulo_guardado",
                f"Subtítulo en español guardado: {ruta.name} ({cand.proveedor})",
                obra_id=obra.id, fichero_id=f.id, proveedor=cand.proveedor, ruta=str(ruta))
            await s.commit()
            return {"guardado": str(ruta), "proveedor": cand.proveedor}
        intentos = int(payload.get("intentos", 0))
        if intentos >= len(ESPERAS):
            # Cadena agotada: se deja de buscar y queda constancia para que el
            # barrido no vuelva a encolar este fichero.
            eventos.registrar(
                s, "subtitulos_agotado",
                f"{obra.titulo}: sin subtítulo en español tras {intentos} reintentos; se deja de buscar",
                nivel="aviso", obra_id=obra.id, fichero_id=f.id, intentos=intentos)
            await s.commit()
            return {"guardado": None, "agotado": True}
        # El sucesor lleva la misma clave única (subs:<id>), pero el índice de
        # trabajos activos la bloquea mientras este trabajo siga en curso:
        # hay que liberar la nuestra antes de encolar.
        await s.execute(update(Trabajo).where(Trabajo.id == ctx.trabajo_id).values(clave_unica=None))
        await encolar(s, "subtitulos.buscar", {"fichero_id": f.id, "intentos": intentos + 1},
                      clave_unica=f"subs:{f.id}",
                      programado_para=ahora + proxima_espera(intentos), commit=False)
        await s.commit()
        return {"guardado": None, "reintento": intentos + 1}


@periodico("subtitulos.barrido", cada_segundos=6 * 3600)
async def barrido_subtitulos(ctx: Contexto, payload: dict) -> dict | None:
    """Agente continuo de subtítulos: encola búsquedas para la biblioteca ya
    existente (la migración no encoló ninguna). Como mucho 25 por pasada; la
    selección vive en sparrow.subtitulos.barrido (lógica pura)."""
    from sparrow.subtitulos.barrido import LIMITE_POR_PASADA, EstadoFichero, seleccionar

    async with ctx.sesion() as s:
        filas = (await s.execute(
            select(Fichero.id, Fichero.duracion_seg, Fichero.audio, Fichero.subs)
        )).all()
        con_sub_es = set((await s.execute(
            select(Subtitulo.fichero_id).where(Subtitulo.idioma == "es")
        )).scalars())
        activos: set[int] = set()
        for clave in (await s.execute(
            select(Trabajo.clave_unica).where(
                Trabajo.tipo == "subtitulos.buscar",
                Trabajo.estado.in_(("pendiente", "en_curso")),
                Trabajo.clave_unica.is_not(None))
        )).scalars():
            if clave.startswith("subs:"):
                try:
                    activos.add(int(clave[5:]))
                except ValueError:
                    continue
        busquedas: dict[int, int] = {}
        for p in (await s.execute(
            select(Trabajo.payload).where(Trabajo.tipo == "subtitulos.buscar")
        )).scalars():
            fid = (p or {}).get("fichero_id")
            if isinstance(fid, int):
                busquedas[fid] = busquedas.get(fid, 0) + 1
        agotados: set[int] = set()
        for datos in (await s.execute(
            select(Evento.datos).where(Evento.tipo == "subtitulos_agotado")
        )).scalars():
            fid = (datos or {}).get("fichero_id")
            if isinstance(fid, int):
                agotados.add(fid)
        estados = [
            EstadoFichero(
                fichero_id=fid,
                sondeado=dur is not None,
                necesita=dur is not None and "es" not in (audio or []) and "es" not in (subs or []),
                tiene_sub_es=fid in con_sub_es,
                activo=fid in activos,
                busquedas=busquedas.get(fid, 0),
                agotado=fid in agotados,
            )
            for fid, dur, audio, subs in filas
        ]
        ids = seleccionar(estados, limite=LIMITE_POR_PASADA)
        for fid in ids:
            await encolar(s, "subtitulos.buscar", {"fichero_id": fid},
                          clave_unica=f"subs:{fid}", commit=False)
        await s.commit()
        return {"encolados": len(ids), "ids": ids}
