"""Integración con Postgres: peticiones.procesar y descargas.seguimiento sin red."""
import json

import httpx
import pytest
from sqlalchemy import select

from sparrow import db, secretos
from sparrow.indexadores import servicio
from sparrow.jobs.cola import Contexto
from sparrow.models import Alias, Cliente, Descarga, Fichero, Indexador, Llamada, Obra, Peticion, Presupuesto, Release
from sparrow.models.sistema import Trabajo



def _ctx(tipo):
    return Contexto(trabajo_id=1, tipo=tipo, intento=1, _fabrica=db.fabrica())


class Red:
    """UNIT3D + Transmission simulados."""

    def __init__(self, nombre_release, carpeta="/media/downloads"):
        self.nombre = nombre_release
        self.carpeta = carpeta
        self.peticiones: list[httpx.Request] = []
        self.terminado = False
        self.tamano = 8 * 1024**3

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.peticiones.append(req)
        if req.url.host == "tracker.example":
            if req.url.path.startswith("/api/torrents/filter"):
                return httpx.Response(200, json={"data": [{"attributes": {
                    "name": self.nombre, "num_file": 2, "files": [], "size": self.tamano, "seeders": 9,
                    "leechers": 0, "times_completed": 3, "created_at": "2026-12-01T00:00:00Z",
                    "download_link": "https://tracker.example/torrent/download/7.k", "details_link": "https://tracker.example/torrents/7",
                    "category_id": 1, "tmdb_id": 27205, "freeleech": "0%"}}]})
            return httpx.Response(200, content=b"d8:announce3:urle")
        if req.headers.get("x-transmission-session-id") != "S":
            return httpx.Response(409, headers={"X-Transmission-Session-Id": "S"})
        c = json.loads(req.content)
        if c["method"] == "torrent-add":
            return httpx.Response(200, json={"result": "success", "arguments": {
                "torrent-added": {"hashString": "AA11", "id": 1, "name": self.nombre}}})
        if c["method"] == "torrent-get":
            return httpx.Response(200, json={"result": "success", "arguments": {"torrents": [{
                "id": 1, "hashString": "aa11", "name": self.nombre, "status": 6 if self.terminado else 4,
                "percentDone": 1.0 if self.terminado else 0.3, "uploadRatio": 0.1, "secondsSeeding": 5,
                "downloadDir": self.carpeta, "labels": ["sparrow"], "error": 0, "errorString": "", "files": []}]}})
        return httpx.Response(200, json={"result": "success", "arguments": {}})


@pytest.fixture
def red(monkeypatch):
    def montar(nombre, carpeta="/media/downloads"):
        r = Red(nombre, carpeta)
        monkeypatch.setattr(servicio, "TRANSPORTE", httpx.MockTransport(r))
        monkeypatch.setattr(secretos, "_cache", {
            "tracker_api": {"token": "T"}, "transmission": {"usuario": "u", "password": "p"}})
        return r
    return montar


async def _datos(s, raiz=None, carpeta="/media/downloads"):
    s.add(Cliente(nombre="Transmission", tipo="transmission", url="http://nas:9091/transmission/rpc",
                  secreto_ref="transmission", ajustes={"carpeta": carpeta, "categorias": {
                      "pelicula": {"etiqueta": "radarr", "carpeta": carpeta + "/radarr"}}}))
    obra = Obra(tmdb_id=27205, tipo="pelicula", titulo="Origen", titulo_original="Inception", anio=2010, raiz=raiz)
    obra.alias = [Alias(titulo="Origen", titulo_normalizado="origen", idioma="es", origen="tmdb_titulo"),
                  Alias(titulo="Inception", titulo_normalizado="inception", idioma="en", origen="tmdb_original")]
    s.add(obra)
    idx = Indexador(nombre="Mi UNIT3D", tipo="unit3d", url_base="https://tracker.example/", secreto_ref="tracker_api", ajustes={"categorias": {"pelicula": ["1"], "serie": ["2"]}, "seed_minimo_segundos": 345600})
    idx.presupuestos = [Presupuesto(ventana_segundos=86400, max_consultas=300, max_grabs=10, intervalo_min_segundos=0)]
    s.add(idx)
    await s.flush()
    p = Peticion(obra_id=obra.id, estado="aprobada")
    s.add(p)
    await s.flush()
    ids = (obra.id, idx.id, p.id)
    await s.commit()
    return ids


async def test_procesar_peticion_de_punta_a_punta(sesion, red):
    from sparrow.indexadores.trabajos import procesar

    r = red("Origen (2010) 1080p BluRay x264 Castellano AC3")
    obra_id, idx_id, p_id = await _datos(sesion)
    res = await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})
    assert res["enviadas"] == 1, res

    busq = r.peticiones[0]
    assert busq.url.params["tmdbId"] == "27205" and busq.url.params["categories[]"] == "1"
    assert busq.headers["user-agent"].startswith("Sparrow/") and busq.headers["authorization"] == "Bearer T"

    sesion.expire_all()
    d = (await sesion.execute(select(Descarga))).scalar_one()
    assert (d.hash, d.estado, d.etiqueta, d.indexador_id) == ("aa11", "encolada", "sparrow", idx_id)
    rel = (await sesion.execute(select(Release))).scalar_one()
    assert rel.rechazo is None and rel.parseo["resolucion"] == 1080 and rel.parseo["_seed_minimo"] == 345600
    llamadas = (await sesion.execute(select(Llamada.tipo, Llamada.resultado).order_by(Llamada.id))).all()
    assert llamadas == [("consulta", "ok"), ("grab", "ok")]
    assert (await sesion.get(Peticion, p_id)).estado == "descargando"

    # segunda vez: ya hay descarga activa, ni una consulta más
    n = len(r.peticiones)
    await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})
    assert len(r.peticiones) == n


async def test_release_que_no_es_la_obra_no_se_descarga(sesion, red):
    from sparrow.indexadores.trabajos import procesar

    red("Otra Pelicula Distinta (2010) 1080p BluRay Castellano")
    obra_id, idx_id, p_id = await _datos(sesion)
    res = await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})
    assert res["enviadas"] == 0 and res["sin_resultado"] == ["pelicula"]
    sesion.expire_all()
    rel = (await sesion.execute(select(Release))).scalar_one()
    assert rel.rechazo.startswith("no coincide")
    assert (await sesion.get(Peticion, p_id)).estado == "buscando"
    assert "No se encontró ningún release" in (await sesion.get(Peticion, p_id)).motivo


async def test_seguimiento_importa_con_hardlink(sesion, red, tmp_path):
    from sparrow.descargas.trabajos import seguimiento
    from sparrow.indexadores.trabajos import procesar

    nombre = "Origen (2010) 1080p BluRay x264 Castellano AC3"
    descargas = tmp_path / "downloads"
    video = descargas / nombre / "origen.mkv"
    video.parent.mkdir(parents=True)
    with open(video, "wb") as f:
        f.truncate(60 * 1024**2)
    r = red(nombre, carpeta=str(descargas))
    obra_id, idx_id, p_id = await _datos(sesion, raiz=str(tmp_path / "Peliculas"))
    await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})

    await seguimiento(_ctx("descargas.seguimiento"), {})
    sesion.expire_all()
    d = (await sesion.execute(select(Descarga))).scalar_one()
    assert d.estado == "descargando" and d.progreso == pytest.approx(0.3)

    r.terminado = True
    res = await seguimiento(_ctx("descargas.seguimiento"), {})
    assert res["importadas"] == 1
    sesion.expire_all()
    f = (await sesion.execute(select(Fichero))).scalar_one()
    assert f.ruta == str(tmp_path / "Peliculas/Origen (2010) {tmdb-27205}/Origen (2010) [Bluray-1080p].mkv")
    assert f.inodo == video.stat().st_ino
    assert (await sesion.get(Peticion, p_id)).estado == "disponible"
    assert (await sesion.execute(select(Trabajo.tipo))).scalars().all() == ["subtitulos.buscar"]


class RedDuplicado(Red):
    """Transmission ya tiene el torrent (de Javi, sembrando desde la biblioteca)."""

    def __call__(self, req):
        if req.url.host != "tracker.example" and req.headers.get("x-transmission-session-id") == "S":
            c = json.loads(req.content)
            self.peticiones.append(req)
            if c["method"] == "torrent-add":
                return httpx.Response(200, json={"result": "success", "arguments": {
                    "torrent-duplicate": {"hashString": "AA11", "id": 1, "name": self.nombre}}})
            if c["method"] == "torrent-get":
                return httpx.Response(200, json={"result": "success", "arguments": {"torrents": [{
                    "id": 1, "hashString": "aa11", "name": self.nombre, "status": 6, "percentDone": 1.0,
                    "uploadRatio": 50.0, "secondsSeeding": 10**8, "downloadDir": self.carpeta,
                    "labels": [], "error": 0, "errorString": "", "files": []}]}})
        return super().__call__(req)


async def test_torrent_duplicado_es_ajeno_y_nunca_se_quita(sesion, monkeypatch, tmp_path):
    from sparrow.descargas.trabajos import seguimiento
    from sparrow.indexadores.trabajos import procesar

    nombre = "Origen (2010) 1080p BluRay x264 Castellano AC3"
    disney = tmp_path / "Peliculas" / "Disney"
    video = disney / nombre / "origen.mkv"
    video.parent.mkdir(parents=True)
    with open(video, "wb") as f:
        f.truncate(60 * 1024**2)
    r = RedDuplicado(nombre, carpeta=str(disney))
    monkeypatch.setattr(servicio, "TRANSPORTE", httpx.MockTransport(r))
    monkeypatch.setattr(secretos, "_cache", {"tracker_api": {"token": "T"}})
    obra_id, idx_id, p_id = await _datos(sesion, raiz=str(tmp_path / "Peliculas"), carpeta=str(tmp_path / "downloads"))
    await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})
    sesion.expire_all()
    d = (await sesion.execute(select(Descarga))).scalar_one()
    assert d.propia is False and d.etiqueta is None

    for _ in range(3):  # seed sobradísimo: aun así, nada de torrent-remove
        await seguimiento(_ctx("descargas.seguimiento"), {})
    metodos = [json.loads(q.content)["method"] for q in r.peticiones if q.url.host != "tracker.example"]
    assert "torrent-remove" not in metodos
    sesion.expire_all()
    d = (await sesion.execute(select(Descarga))).scalar_one()
    assert d.estado == "importada"
    f = (await sesion.execute(select(Fichero))).scalar_one()
    assert f.ruta == str(video) and f.inodo == video.stat().st_ino  # registrado en su sitio, sin hardlink
    assert video.stat().st_nlink == 1
    assert (await sesion.get(Peticion, p_id)).estado == "disponible"


async def test_peticion_de_episodios_sueltos_solo_busca_esos(sesion, red):
    """Petición con episodios (numeración TMDB): el motor no intenta el resto de la temporada."""
    from datetime import date

    from sparrow.indexadores.trabajos import procesar
    from sparrow.models import Episodio, PeticionEpisodio, PeticionTemporada, Temporada

    red("Otra Cosa S05E09 1080p WEB-DL Castellano")  # nada casa: queda en sin_resultado
    obra = Obra(tmdb_id=1399, tipo="serie", titulo="Juego de tronos", titulo_original="Game of Thrones", anio=2011)
    obra.alias = [Alias(titulo="Juego de tronos", titulo_normalizado="juego de tronos", idioma="es", origen="tmdb_titulo")]
    sesion.add(obra)
    idx = Indexador(nombre="Mi UNIT3D", tipo="unit3d", url_base="https://tracker.example/", secreto_ref="tracker_api", ajustes={"categorias": {"pelicula": ["1"], "serie": ["2"]}, "seed_minimo_segundos": 345600})
    idx.presupuestos = [Presupuesto(ventana_segundos=86400, max_consultas=300, max_grabs=10, intervalo_min_segundos=0)]
    sesion.add_all([idx,
                    Cliente(nombre="Transmission", tipo="transmission", url="http://nas:9091/transmission/rpc")])
    await sesion.flush()
    t = Temporada(obra_id=obra.id, numero=1)
    sesion.add(t)
    await sesion.flush()
    sesion.add_all([Episodio(obra_id=obra.id, temporada_id=t.id, numero=n, fecha_emision=date(2011, 4, n))
                    for n in (1, 2, 3)])
    p = Peticion(obra_id=obra.id, estado="aprobada")
    p.temporadas = [PeticionTemporada(numero=1)]
    p.episodios = [PeticionEpisodio(temporada=1, numero=2)]
    sesion.add(p)
    await sesion.commit()
    res = await procesar(_ctx("peticiones.procesar"), {"peticion_id": p.id})
    assert res["enviadas"] == 0 and res["sin_resultado"] == ["S01E02"], res


async def test_serie_con_mapa_busca_y_casa_con_la_temporada_oficial(sesion, red):
    """Boticaria: TMDB S01E54 se pide al UNIT3D como temporada 3 y casa con «S03E06»."""
    from datetime import date

    from sparrow.catalogo.numeracion import MapaTemporadas
    from sparrow.indexadores.trabajos import procesar
    from sparrow.models import Episodio, PeticionEpisodio, PeticionTemporada, Temporada

    r = red("Los diarios de la boticaria S03E06 1080p WEB-DL Castellano [HDO]")
    r.tamano = 1024**3  # un episodio de 24 min
    obra = Obra(tmdb_id=220542, tipo="serie", titulo="Los diarios de la boticaria", titulo_original="Kusuriya no Hitorigoto",
                anio=2023, mapa_temporadas=MapaTemporadas.desde_texto("1: 1-24\n2: 25-48\n3: 49-").model_dump())
    obra.alias = [Alias(titulo="Los diarios de la boticaria", titulo_normalizado="los diarios de la boticaria",
                        idioma="es", origen="tmdb_titulo")]
    sesion.add(obra)
    idx = Indexador(nombre="Mi UNIT3D", tipo="unit3d", url_base="https://tracker.example/", secreto_ref="tracker_api", ajustes={"categorias": {"pelicula": ["1"], "serie": ["2"]}, "seed_minimo_segundos": 345600})
    idx.presupuestos = [Presupuesto(ventana_segundos=86400, max_consultas=300, max_grabs=10, intervalo_min_segundos=0)]
    sesion.add_all([idx,
                    Cliente(nombre="Transmission", tipo="transmission", url="http://nas:9091/transmission/rpc")])
    await sesion.flush()
    t = Temporada(obra_id=obra.id, numero=1)
    sesion.add(t)
    await sesion.flush()
    eps = {n: Episodio(obra_id=obra.id, temporada_id=t.id, numero=n, fecha_emision=date(2024, 1, 1)) for n in range(1, 61)}
    sesion.add_all(eps.values())
    p = Peticion(obra_id=obra.id, estado="aprobada")
    p.temporadas = [PeticionTemporada(numero=1)]
    p.episodios = [PeticionEpisodio(temporada=1, numero=54)]
    sesion.add(p)
    await sesion.commit()
    ep54 = eps[54].id

    res = await procesar(_ctx("peticiones.procesar"), {"peticion_id": p.id})
    assert res["enviadas"] == 1, res
    busq = r.peticiones[0]
    assert busq.url.params["seasonNumber"] == "3"
    sesion.expire_all()
    d = (await sesion.execute(select(Descarga))).scalar_one()
    assert d.episodio_id == ep54
    rel = (await sesion.execute(select(Release).where(Release.rechazo.is_(None)))).scalar_one()
    assert rel.parseo["temporadas"] == [1] and rel.parseo["episodios"] == [54]
    assert rel.parseo["_oficial"]["temporadas"] == [3]


# --- Pack de respaldo con descarga parcial ---
class RedSerie:
    """UNIT3D con varios releases de serie + Transmission con ficheros de pack."""

    def __init__(self, releases, ficheros_pack=None, carpeta="/media/downloads"):
        self.releases = releases  # [(nombre, tamano)]
        self.ficheros_pack = ficheros_pack or []  # nombres dentro del torrent
        self.carpeta = carpeta
        self.peticiones: list[httpx.Request] = []
        self.metodos: list[tuple[str, dict]] = []  # (método, argumentos) de Transmission
        self.hash = "bb22"
        self.hashes: list[str] = []  # si se rellena, cada torrent-add usa el siguiente
        self.terminado = False
        self.ratio = 0.1
        self.segundos_seed = 5
        self.ocultar_ficheros = False  # magnet sin metadatos todavía

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.peticiones.append(req)
        if req.url.host == "tracker.example":
            if req.url.path.startswith("/api/torrents/filter"):
                return httpx.Response(200, json={"data": [{"attributes": {
                    "name": nombre, "num_file": 10, "files": [], "size": tamano, "seeders": 9,
                    "leechers": 0, "times_completed": 3, "created_at": "2026-12-01T00:00:00Z",
                    "download_link": f"https://tracker.example/torrent/download/{i}.k",
                    "details_link": f"https://tracker.example/torrents/{i}",
                    "category_id": 2, "tmdb_id": 12345, "freeleech": "0%"}}
                    for i, (nombre, tamano) in enumerate(self.releases)]})
            return httpx.Response(200, content=b"d8:announce3:urle")
        if req.headers.get("x-transmission-session-id") != "S":
            return httpx.Response(409, headers={"X-Transmission-Session-Id": "S"})
        c = json.loads(req.content)
        self.metodos.append((c["method"], c.get("arguments", {})))
        if c["method"] == "torrent-add":
            if self.hashes:
                self.hash = self.hashes.pop(0)
            return httpx.Response(200, json={"result": "success", "arguments": {
                "torrent-added": {"hashString": self.hash.upper(), "id": 1, "name": self.releases[0][0]}}})
        if c["method"] == "torrent-get":
            ficheros = [] if self.ocultar_ficheros else [
                {"name": n, "length": 1024**3, "bytesCompleted": 1024**3 if self.terminado else 0}
                for n in self.ficheros_pack]
            return httpx.Response(200, json={"result": "success", "arguments": {"torrents": [{
                "id": 1, "hashString": self.hash, "name": self.releases[0][0],
                "status": 6 if self.terminado else 4,
                "percentDone": 1.0 if self.terminado else 0.1,
                "uploadRatio": self.ratio, "secondsSeeding": self.segundos_seed,
                "downloadDir": self.carpeta, "labels": ["sparrow"], "error": 0, "errorString": "",
                "files": ficheros,
                "fileStats": [{"wanted": True, "priority": 0, "bytesCompleted": 0} for _ in ficheros]}]}})
        return httpx.Response(200, json={"result": "success", "arguments": {}})


@pytest.fixture
def red_serie(monkeypatch):
    def montar(releases, ficheros_pack=None, carpeta="/media/downloads"):
        r = RedSerie(releases, ficheros_pack, carpeta)
        monkeypatch.setattr(servicio, "TRANSPORTE", httpx.MockTransport(r))
        monkeypatch.setattr(secretos, "_cache", {
            "tracker_api": {"token": "T"}, "transmission": {"usuario": "u", "password": "p"}})
        return r
    return montar


async def _datos_serie(s, con_fichero=range(1, 10), total=10, raiz=None, carpeta="/media/downloads"):
    """Tulsa King T2 con los episodios `con_fichero` ya en biblioteca."""
    from datetime import date

    from sparrow.models import Episodio, PeticionTemporada, Temporada

    s.add(Cliente(nombre="Transmission", tipo="transmission", url="http://nas:9091/transmission/rpc",
                  secreto_ref="transmission", ajustes={"carpeta": carpeta}))
    obra = Obra(tmdb_id=12345, tipo="serie", titulo="Tulsa King", titulo_original="Tulsa King",
                anio=2022, raiz=raiz)
    obra.alias = [Alias(titulo="Tulsa King", titulo_normalizado="tulsa king", idioma="es", origen="tmdb_titulo")]
    s.add(obra)
    idx = Indexador(nombre="Mi UNIT3D", tipo="unit3d", url_base="https://tracker.example/", secreto_ref="tracker_api", ajustes={"categorias": {"pelicula": ["1"], "serie": ["2"]}, "seed_minimo_segundos": 345600})
    idx.presupuestos = [Presupuesto(ventana_segundos=86400, max_consultas=300, max_grabs=10, intervalo_min_segundos=0)]
    s.add(idx)
    await s.flush()
    t = Temporada(obra_id=obra.id, numero=2)
    s.add(t)
    await s.flush()
    eps = {n: Episodio(obra_id=obra.id, temporada_id=t.id, numero=n, fecha_emision=date(2024, 9, n))
           for n in range(1, total + 1)}
    s.add_all(eps.values())
    await s.flush()
    for n in con_fichero:
        s.add(Fichero(obra_id=obra.id, episodio_id=eps[n].id,
                      ruta=f"/biblioteca/Tulsa King/Season 02/Tulsa King - S02E{n:02d}.mkv", tamano=1024**3))
    p = Peticion(obra_id=obra.id, estado="aprobada")
    p.temporadas = [PeticionTemporada(numero=2)]
    s.add(p)
    await s.commit()
    return obra.id, p.id, {n: e.id for n, e in eps.items()}


PACK_TULSA = ("Tulsa King S02 1080p WEB-DL Castellano", 15 * 1024**3)
FICHEROS_PACK = [f"Tulsa King S02/Tulsa.King.S02E{n:02d}.1080p.WEB-DL.Castellano.mkv" for n in range(1, 11)]


async def test_respaldo_pack_solo_descarga_el_que_falta(sesion, red_serie):
    """9 de 10 en biblioteca y el último solo sale en el megapack: se coge el pack
    pero solo se descarga el fichero del capítulo que falta."""
    from sparrow.indexadores.trabajos import procesar

    r = red_serie([PACK_TULSA], FICHEROS_PACK)
    obra_id, p_id, _ = await _datos_serie(sesion)
    res = await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})
    assert res["enviadas"] == 1 and res["sin_resultado"] == [], res

    sesion.expire_all()
    d = (await sesion.execute(select(Descarga))).scalar_one()
    assert d.episodio_id is None
    assert d.objetivo == {"temporada": 2, "episodios": [10], "seleccion_aplicada": True}
    metodos = dict()
    for m, args in r.metodos:
        metodos.setdefault(m, []).append(args)
    assert metodos["torrent-add"][0]["paused"] is True  # .torrent: pausado hasta seleccionar
    assert metodos["torrent-set"][0]["files-wanted"] == [9]
    assert metodos["torrent-set"][0]["files-unwanted"] == list(range(9))
    assert "torrent-start" in metodos


async def test_respaldo_no_se_usa_si_el_suelto_aparece(sesion, red_serie):
    from sparrow.indexadores.trabajos import procesar

    r = red_serie([PACK_TULSA, ("Tulsa King S02E10 1080p WEB-DL Castellano", 1536 * 1024**2)],
                  FICHEROS_PACK)
    obra_id, p_id, eps = await _datos_serie(sesion)
    res = await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})
    assert res["enviadas"] == 1 and res["sin_resultado"] == [], res
    sesion.expire_all()
    d = (await sesion.execute(select(Descarga))).scalar_one()
    assert d.episodio_id == eps[10] and d.objetivo is None
    assert "torrent-set" not in [m for m, _ in r.metodos]


async def test_respaldo_no_duplica_si_ya_hay_uno_activo(sesion, red_serie):
    """Ya hay un pack de respaldo activo para la temporada: no se coge otro."""
    from sparrow.indexadores.trabajos import procesar

    r = red_serie([PACK_TULSA], FICHEROS_PACK)
    obra_id, p_id, _ = await _datos_serie(sesion, con_fichero=range(1, 9))  # faltan 9 y 10
    sesion.add(Descarga(hash="cc33", obra_id=obra_id, nombre="pack anterior", estado="descargando",
                        objetivo={"temporada": 2, "episodios": [9], "seleccion_aplicada": True}))
    await sesion.commit()
    res = await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})
    assert res["enviadas"] == 0 and res["sin_resultado"] == ["S02E10"], res
    assert "torrent-add" not in [m for m, _ in r.metodos]


async def test_pack_con_rango_temporada_completa(sesion, red_serie):
    """Temporada vacía y pack titulado con rango: cuenta como pack de temporada."""
    from sparrow.indexadores.trabajos import procesar

    r = red_serie([("Tulsa King S02E01-E10 1080p WEB-DL Castellano", 15 * 1024**3)], FICHEROS_PACK)
    obra_id, p_id, _ = await _datos_serie(sesion, con_fichero=[])
    res = await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})
    assert res["enviadas"] == 1 and res["sin_resultado"] == [], res
    sesion.expire_all()
    d = (await sesion.execute(select(Descarga))).scalar_one()
    assert d.episodio_id is None and d.objetivo is None  # pack completo, sin parcial
    assert "torrent-set" not in [m for m, _ in r.metodos]


async def test_respaldo_sin_ficheros_que_casen_quita_y_falla(sesion, red_serie):
    """El pack no contiene el capítulo que falta: se quita borrando datos y el
    episodio queda pendiente, sin descargar el pack entero."""
    from sparrow.indexadores.trabajos import procesar

    r = red_serie([PACK_TULSA], FICHEROS_PACK[:9])  # dentro no viene el E10
    obra_id, p_id, _ = await _datos_serie(sesion)
    res = await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})
    assert res["enviadas"] == 0 and res["sin_resultado"] == ["S02E10"], res
    sesion.expire_all()
    d = (await sesion.execute(select(Descarga))).scalar_one()
    assert d.estado == "fallida"
    quitar = [args for m, args in r.metodos if m == "torrent-remove"]
    assert quitar and quitar[0]["delete-local-data"] is True
    assert "torrent-set" not in [m for m, _ in r.metodos]


async def test_seguimiento_aplica_seleccion_pendiente(sesion, red_serie, monkeypatch):
    """Magnet sin metadatos en el grab: la selección queda pendiente y el
    seguimiento la aplica cuando los ficheros ya se conocen."""
    from sparrow.descargas import parcial
    from sparrow.descargas.trabajos import seguimiento
    from sparrow.indexadores.trabajos import procesar

    monkeypatch.setattr(parcial, "ESPERA_FICHEROS_SEG", 0.0)
    r = red_serie([PACK_TULSA], FICHEROS_PACK)
    r.ocultar_ficheros = True
    obra_id, p_id, _ = await _datos_serie(sesion)
    res = await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})
    assert res["enviadas"] == 1, res
    sesion.expire_all()
    d = (await sesion.execute(select(Descarga))).scalar_one()
    assert d.objetivo["seleccion_aplicada"] is False
    assert "torrent-set" not in [m for m, _ in r.metodos]

    r.ocultar_ficheros = False  # llegan los metadatos
    await seguimiento(_ctx("descargas.seguimiento"), {})
    sesion.expire_all()
    d = (await sesion.execute(select(Descarga))).scalar_one()
    assert d.objetivo["seleccion_aplicada"] is True and d.estado == "descargando"
    ajuste = [args for m, args in r.metodos if m == "torrent-set"][0]
    assert ajuste["files-wanted"] == [9] and ajuste["files-unwanted"] == list(range(9))


async def test_importacion_con_objetivo_solo_el_que_falta_y_borrado_tras_seed(sesion, red_serie, tmp_path):
    """Pack de respaldo terminado: se importa solo el episodio objetivo (el
    placeholder del resto no se enlaza) y tras el seed se borran los datos."""
    from sparrow.descargas.trabajos import seguimiento

    nombre_pack = PACK_TULSA[0]
    descargas = tmp_path / "downloads"
    carpeta_pack = descargas / nombre_pack
    carpeta_pack.mkdir(parents=True)
    for n in (9, 10):  # el 9 es un placeholder preasignado, también grande
        with open(carpeta_pack / f"Tulsa.King.S02E{n:02d}.1080p.WEB-DL.Castellano.mkv", "wb") as f:
            f.truncate(60 * 1024**2)
    r = red_serie([PACK_TULSA], FICHEROS_PACK, carpeta=str(descargas))
    r.terminado = True
    r.ratio = 2.0
    r.segundos_seed = 100000
    obra_id, p_id, eps = await _datos_serie(sesion, raiz=str(tmp_path / "Series"), carpeta=str(descargas))
    cli = (await sesion.execute(select(Cliente))).scalar_one()
    sesion.add(Descarga(hash=r.hash, obra_id=obra_id, cliente_id=cli.id, nombre=nombre_pack,
                        estado="descargando", carpeta=str(descargas), etiqueta="sparrow",
                        objetivo={"temporada": 2, "episodios": [10], "seleccion_aplicada": True}))
    await sesion.commit()

    res = await seguimiento(_ctx("descargas.seguimiento"), {})
    assert res["importadas"] == 1, res
    sesion.expire_all()
    ficheros = (await sesion.execute(
        select(Fichero).where(Fichero.descarga_id.is_not(None)))).scalars().all()
    assert [f.episodio_id for f in ficheros] == [eps[10]]
    destino = tmp_path / "Series/Tulsa King (2022) {tmdb-12345}/Season 02"
    assert list(destino.glob("*S02E10*")) and not list(destino.glob("*S02E09*"))

    await seguimiento(_ctx("descargas.seguimiento"), {})  # seed cumplido: quitar y borrar
    quitar = [args for m, args in r.metodos if m == "torrent-remove"]
    assert quitar and quitar[0]["delete-local-data"] is True
    sesion.expire_all()
    d = (await sesion.execute(select(Descarga).where(Descarga.hash == r.hash))).scalar_one()
    assert d.estado == "eliminada"


async def test_respaldo_con_pack_titulado_con_rango(sesion, red_serie):
    from sparrow.indexadores.trabajos import procesar

    r = red_serie([("Tulsa King S02E01-E10 1080p WEB-DL Castellano", 15 * 1024**3)], FICHEROS_PACK)
    obra_id, p_id, _ = await _datos_serie(sesion)
    res = await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})
    assert res["enviadas"] == 1 and res["sin_resultado"] == [], res
    sesion.expire_all()
    d = (await sesion.execute(select(Descarga))).scalar_one()
    assert d.objetivo == {"temporada": 2, "episodios": [10], "seleccion_aplicada": True}
    ajuste = [args for m, args in r.metodos if m == "torrent-set"][0]
    assert ajuste["files-wanted"] == [9]


async def test_respaldo_con_mapa_de_numeracion(sesion, red_serie):
    """Boticaria: falta TMDB S01E54 (= oficial S03E06) y solo sale el pack oficial
    S03; el objetivo va en TMDB y la selección casa el fichero S03E06."""
    from datetime import date

    from sparrow.catalogo.numeracion import MapaTemporadas
    from sparrow.indexadores.trabajos import procesar
    from sparrow.models import Episodio, PeticionTemporada, Temporada

    ficheros = [f"Los diarios de la boticaria S03/Los.diarios.de.la.boticaria.S03E{n:02d}.1080p.WEB-DL.Castellano.mkv"
                for n in range(1, 13)]
    r = red_serie([("Los diarios de la boticaria S03 1080p WEB-DL Castellano [HDO]", 12 * 1024**3)], ficheros)
    obra = Obra(tmdb_id=220542, tipo="serie", titulo="Los diarios de la boticaria",
                titulo_original="Kusuriya no Hitorigoto", anio=2023,
                mapa_temporadas=MapaTemporadas.desde_texto("1: 1-24\n2: 25-48\n3: 49-").model_dump())
    obra.alias = [Alias(titulo="Los diarios de la boticaria", titulo_normalizado="los diarios de la boticaria",
                        idioma="es", origen="tmdb_titulo")]
    sesion.add(obra)
    idx = Indexador(nombre="Mi UNIT3D", tipo="unit3d", url_base="https://tracker.example/", secreto_ref="tracker_api", ajustes={"categorias": {"pelicula": ["1"], "serie": ["2"]}, "seed_minimo_segundos": 345600})
    idx.presupuestos = [Presupuesto(ventana_segundos=86400, max_consultas=300, max_grabs=10, intervalo_min_segundos=0)]
    sesion.add_all([idx,
                    Cliente(nombre="Transmission", tipo="transmission", url="http://nas:9091/transmission/rpc",
                            secreto_ref="transmission", ajustes={"carpeta": "/media/downloads"})])
    await sesion.flush()
    t = Temporada(obra_id=obra.id, numero=1)
    sesion.add(t)
    await sesion.flush()
    eps = {n: Episodio(obra_id=obra.id, temporada_id=t.id, numero=n, fecha_emision=date(2024, 1, 1))
           for n in range(1, 61)}
    sesion.add_all(eps.values())
    await sesion.flush()
    for n in range(1, 61):
        if n != 54:
            sesion.add(Fichero(obra_id=obra.id, episodio_id=eps[n].id,
                               ruta=f"/biblioteca/Boticaria/S01E{n:02d}.mkv", tamano=1024**3))
    p = Peticion(obra_id=obra.id, estado="aprobada")
    p.temporadas = [PeticionTemporada(numero=1)]
    sesion.add(p)
    await sesion.commit()

    res = await procesar(_ctx("peticiones.procesar"), {"peticion_id": p.id})
    assert res["enviadas"] == 1 and res["sin_resultado"] == [], res
    sesion.expire_all()
    d = (await sesion.execute(select(Descarga))).scalar_one()
    assert d.objetivo == {"temporada": 1, "episodios": [54], "seleccion_aplicada": True}
    ajuste = [args for m, args in r.metodos if m == "torrent-set"][0]
    assert ajuste["files-wanted"] == [5]  # S03E06 dentro del pack oficial


async def test_seguimiento_sin_coincidencias_quita_y_falla(sesion, red_serie):
    from sparrow.descargas.trabajos import seguimiento

    r = red_serie([PACK_TULSA], FICHEROS_PACK[:9])  # el pack no trae el E10
    obra_id, p_id, _ = await _datos_serie(sesion)
    cli = (await sesion.execute(select(Cliente))).scalar_one()
    sesion.add(Descarga(hash=r.hash, obra_id=obra_id, cliente_id=cli.id, nombre=PACK_TULSA[0],
                        estado="descargando", carpeta="/media/downloads", etiqueta="sparrow",
                        objetivo={"temporada": 2, "episodios": [10], "seleccion_aplicada": False}))
    await sesion.commit()
    res = await seguimiento(_ctx("descargas.seguimiento"), {})
    assert res["fallidas"] == 1, res
    sesion.expire_all()
    d = (await sesion.execute(select(Descarga))).scalar_one()
    assert d.estado == "fallida"
    quitar = [args for m, args in r.metodos if m == "torrent-remove"]
    assert quitar and quitar[0]["delete-local-data"] is True


async def test_grabs_agotados_a_mitad_no_pierden_lo_avanzado_ni_reagarran(sesion, red_serie):
    """Clase de fallo Ranma: serie con más episodios que grabs/día. Al agotarse el
    presupuesto a mitad de pasada, lo ya grabado debe persistir (descargas y
    releases), la petición queda reprogramada y la siguiente pasada no vuelve a
    gastar grabs en los episodios ya en curso; al liberarse la ventana, termina."""
    from datetime import date, timedelta

    from sqlalchemy import func, update

    from sparrow.indexadores.gobernador import PresupuestoAgotado
    from sparrow.indexadores.trabajos import procesar
    from sparrow.models import Episodio, PeticionTemporada, Temporada

    releases = [(f"Serie Inventada S01E{n:02d} 1080p WEB-DL Castellano", 1536 * 1024**2)
                for n in range(1, 5)]
    r = red_serie(releases)
    r.hashes = ["aa01", "aa02", "aa03", "aa04"]
    sesion.add(Cliente(nombre="Transmission", tipo="transmission",
                       url="http://nas:9091/transmission/rpc", secreto_ref="transmission",
                       ajustes={"carpeta": "/media/downloads"}))
    obra = Obra(tmdb_id=999001, tipo="serie", titulo="Serie Inventada",
                titulo_original="Serie Inventada", anio=2024)
    obra.alias = [Alias(titulo="Serie Inventada", titulo_normalizado="serie inventada",
                        idioma="es", origen="tmdb_titulo")]
    sesion.add(obra)
    idx = Indexador(nombre="Mi UNIT3D", tipo="unit3d", url_base="https://tracker.example/",
                    secreto_ref="tracker_api",
                    ajustes={"categorias": {"pelicula": ["1"], "serie": ["2"]}})
    idx.presupuestos = [Presupuesto(ventana_segundos=86400, max_consultas=300, max_grabs=2,
                                    intervalo_min_segundos=0)]
    sesion.add(idx)
    await sesion.flush()
    t = Temporada(obra_id=obra.id, numero=1)
    sesion.add(t)
    await sesion.flush()
    eps = {n: Episodio(obra_id=obra.id, temporada_id=t.id, numero=n,
                       fecha_emision=date(2024, 1, n)) for n in range(1, 5)}
    sesion.add_all(eps.values())
    p = Peticion(obra_id=obra.id, estado="aprobada")
    p.temporadas = [PeticionTemporada(numero=1)]
    sesion.add(p)
    await sesion.commit()
    p_id = p.id
    ep_ids = {n: e.id for n, e in eps.items()}

    async def grabs() -> int:
        return (await sesion.execute(
            select(func.count()).select_from(Llamada).where(Llamada.tipo == "grab"))).scalar_one()

    # Pasada 1: caben 2 grabs de 4 episodios; el tercero agota el presupuesto.
    with pytest.raises(PresupuestoAgotado):
        await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})
    sesion.expire_all()
    descargas = (await sesion.execute(select(Descarga).order_by(Descarga.episodio_id))).scalars().all()
    assert [d.episodio_id for d in descargas] == [ep_ids[1], ep_ids[2]]  # lo avanzado persiste
    assert await grabs() == 2
    assert (await sesion.get(Peticion, p_id)).estado == "buscando"  # no se da por descargando/completa

    # Pasada 2 sin ventana liberada: ni un grab más, nada se duplica.
    with pytest.raises(PresupuestoAgotado):
        await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})
    sesion.expire_all()
    assert (await sesion.execute(select(func.count()).select_from(Descarga))).scalar_one() == 2
    assert await grabs() == 2

    # Ventana liberada (las llamadas caducan): termina los dos que faltaban.
    await sesion.execute(update(Llamada).where(Llamada.tipo == "grab")
                         .values(fecha=Llamada.fecha - timedelta(days=2)))
    await sesion.commit()
    res = await procesar(_ctx("peticiones.procesar"), {"peticion_id": p_id})
    assert res["enviadas"] == 2, res
    sesion.expire_all()
    descargas = (await sesion.execute(select(Descarga).order_by(Descarga.episodio_id))).scalars().all()
    assert [d.episodio_id for d in descargas] == [ep_ids[n] for n in range(1, 5)]
    assert await grabs() == 4  # 2 + 2: ningún episodio se grabó dos veces
    assert (await sesion.get(Peticion, p_id)).estado == "descargando"
