import base64
import json
import os

import httpx
import pytest

from sparrow.descargas.importacion import (
    DestinoObra, ErrorImportacion, MapeoRutas, importar, ruta_destino,
)
from sparrow.descargas.seed import ReglaSeed, puede_quitarse
from sparrow.descargas.seguimiento import siguiente_paso
from sparrow.descargas.transmission import Torrent, Transmission


class RPCFalso:
    def __init__(self):
        self.cuerpos = []

    def __call__(self, req: httpx.Request):
        if req.headers.get("x-transmission-session-id") != "SID":
            return httpx.Response(409, headers={"X-Transmission-Session-Id": "SID"})
        c = json.loads(req.content)
        self.cuerpos.append(c)
        if c["method"] == "torrent-add":
            return httpx.Response(200, json={"result": "success", "arguments": {
                "torrent-added": {"hashString": "ABCDEF", "id": 1, "name": "x"}}})
        if c["method"] == "torrent-get":
            return httpx.Response(200, json={"result": "success", "arguments": {"torrents": [{
                "id": 1, "hashString": "abcdef", "name": "x", "status": 6, "percentDone": 1.0,
                "uploadRatio": 1.2, "secondsSeeding": 10, "downloadDir": "/media/downloads",
                "labels": ["sparrow"], "error": 0, "errorString": "", "files": [{"name": "x/a.mkv", "length": 5}]}]}})
        return httpx.Response(200, json={"result": "success", "arguments": {}})


async def test_transmission_session_id_y_etiqueta():
    rpc = RPCFalso()
    t = Transmission("http://nas:9091/transmission/rpc", "u", "p", transporte=httpx.MockTransport(rpc))
    h, dup = await t.anadir(torrent=b"d4:infoe", carpeta="/media/downloads")
    assert (h, dup) == ("abcdef", False)
    args = rpc.cuerpos[0]["arguments"]
    assert base64.b64decode(args["metainfo"]) == b"d4:infoe" and args["labels"] == ["sparrow"]
    (tor,) = await t.torrents(["abcdef"])
    assert tor.terminado and tor.estado == "sembrando" and tor.ficheros[0]["nombre"] == "x/a.mkv"


def _t(**kw):
    base = dict(id=1, hash="h", nombre="n", estado="descargando", progreso=0.5, ratio=0.0,
                segundos_seed=0, carpeta="/d", etiquetas=["sparrow"], terminado=False)
    base.update(kw)
    return Torrent(**base)


def test_maquina_de_estados():
    r = ReglaSeed(ratio_minimo=1.0, segundos_minimos=86400)
    assert siguiente_paso("encolada", _t(), r).estado == "descargando"
    assert siguiente_paso("descargando", None, r).estado == "fallida"
    p = siguiente_paso("descargando", _t(terminado=True, progreso=1.0), r)
    assert (p.estado, p.accion) == ("sembrando", "importar")
    assert siguiente_paso("importada", _t(terminado=True, ratio=0.2), r).accion is None
    p = siguiente_paso("importada", _t(terminado=True, ratio=1.5), r)
    assert (p.estado, p.accion) == ("eliminada", "quitar")
    # mínimo del tracker (4 días) manda aunque el ratio se cumpla
    assert siguiente_paso("importada", _t(terminado=True, ratio=3, segundos_seed=3600), r, 345600).accion is None
    # lo que no lleva la etiqueta propia no se quita
    assert siguiente_paso("importada", _t(terminado=True, ratio=3, etiquetas=["manual"]), r).accion is None


def test_seed():
    assert not puede_quitarse(0.5, 100, ReglaSeed())
    assert puede_quitarse(1.0, 100, ReglaSeed())
    assert not puede_quitarse(1.0, 100, ReglaSeed(basta_una=False))


def _video(p, tam=60 * 1024**2):
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "wb") as f:
        f.truncate(tam)
    return p


def test_importar_pelicula_hardlink(tmp_path):
    dl = tmp_path / "downloads" / "Peli.2020.1080p"
    v = _video(dl / "Peli.2020.1080p.mkv")
    _video(dl / "sample.mkv")
    (dl / "Peli.2020.1080p.es.srt").write_text("1")
    obra = DestinoObra("pelicula", str(tmp_path / "Peliculas"), "Peli: la vuelta", 2020, 555)
    (imp,) = importar(dl, obra, "Bluray-1080p", lambda n: ([], []))
    assert imp.destino == tmp_path / "Peliculas/Peli la vuelta (2020) {tmdb-555}/Peli la vuelta (2020) [Bluray-1080p].mkv"
    assert os.stat(imp.destino).st_ino == os.stat(v).st_ino
    assert imp.destino.with_name(imp.destino.stem + ".es.srt").exists()
    # repetir es idempotente
    (imp2,) = importar(dl, obra, "Bluray-1080p", lambda n: ([], []))
    assert imp2.ya_existia


def test_importar_pack_serie(tmp_path):
    dl = tmp_path / "dl" / "Serie T1"
    for e in (1, 2, 3):
        _video(dl / f"Serie.S01E0{e}.mkv")
    obra = DestinoObra("serie", str(tmp_path / "Series"), "Serie", 1990, 77, temporada=1, episodios=[2, 3])

    def parsear(n):
        import re
        m = re.search(r"S(\d+)E(\d+)", n)
        return [int(m[1])], [int(m[2])]

    hechos = importar(dl, obra, "", parsear)
    assert sorted(h.episodio for h in hechos) == [2, 3]
    assert hechos[0].destino.parent == tmp_path / "Series/Serie (1990) {tmdb-77}/Season 01"


def test_pelicula_con_varios_videos_va_a_manual(tmp_path):
    dl = tmp_path / "dl"
    _video(dl / "a.mkv"); _video(dl / "b.mkv")
    with pytest.raises(ErrorImportacion):
        importar(dl, DestinoObra("pelicula", str(tmp_path), "X", 2000, 1), "", lambda n: ([], []))


def test_mapeo_rutas():
    m = MapeoRutas("/data", "/media")
    assert str(m.a_local("/data/downloads/x")) == "/media/downloads/x"


def test_subs_con_corchetes_en_el_nombre(tmp_path):
    dl = tmp_path / "dl" / "[SubsPlease] Peli (1080p)"
    _video(dl / "[SubsPlease] Peli (1080p).mkv")
    (dl / "[SubsPlease] Peli (1080p).es.ass").write_text("1")
    obra = DestinoObra("pelicula", str(tmp_path / "Peliculas"), "Peli", 2021, 9)
    (imp,) = importar(dl, obra, "", lambda n: ([], []))
    assert imp.destino.with_name(imp.destino.stem + ".es.ass").exists()


def test_carpeta_existente_de_la_obra():
    from sparrow.descargas.importacion import carpeta_existente

    rutas = ["/v/Series/Boticaria/Season 01/a.mkv", "/v/Series/Boticaria/Season 02/b.mkv", "/v/Otra/x.mkv"]
    assert carpeta_existente("/v/Series", rutas) == "Boticaria"
    assert carpeta_existente("/v/Series", []) is None
    d = DestinoObra("serie", "/v/Series", "Los diarios de la boticaria", 2023, 220542, 1, [3], "Boticaria")
    assert str(ruta_destino(d, ".mkv", "WEBDL-1080p", 1, 3)).startswith("/v/Series/Boticaria/Season 01/")


def test_ajena_nunca_se_quita_y_no_se_borra_fuera_de_downloads():
    from sparrow.descargas.importacion import dentro_de

    t = Torrent(id=1, hash="h", nombre="x", estado="sembrando", progreso=1.0, ratio=9.0, segundos_seed=10**8,
                carpeta="/media/downloads/radarr", etiquetas=["sparrow"], terminado=True)
    assert siguiente_paso("importada", t, ReglaSeed()).accion == "quitar"
    assert siguiente_paso("importada", t, ReglaSeed(), propia=False).accion is None
    assert dentro_de("/media/downloads/radarr", "/media/downloads")
    assert dentro_de("/media/downloads", "/media/downloads/")
    assert not dentro_de("/media/Peliculas/Disney", "/media/downloads")
    assert not dentro_de("/media/downloads/../Peliculas", "/media/downloads")
    assert not dentro_de("/media/downloads2", "/media/downloads")


def test_ruta_para_plex():
    from sparrow.descargas.plex import ruta_para_plex

    rutas = {"local": "/media", "remota": "/data"}
    assert ruta_para_plex("/media/Series/Boticaria/Season 01", rutas) == "/data/Series/Boticaria/Season 01"
    assert ruta_para_plex("/media", rutas) == "/data"
    assert ruta_para_plex("/mediaotro/x", rutas) == "/mediaotro/x"
    assert ruta_para_plex("/media/Peliculas/X", None) == "/media/Peliculas/X"


def test_importar_serie_con_mapa_casa_en_tmdb_y_nombra_en_oficial(tmp_path):
    """Boticaria: el fichero «S03E06» es el episodio TMDB S01E54 y se guarda como Season 03/S03E06."""
    from sparrow.catalogo.numeracion import MapaTemporadas
    from sparrow.catalogo.parser import parsear_release
    from sparrow.descargas.importacion import DestinoObra, importar
    from sparrow.indexadores.numeracion_obra import Numeracion

    num = Numeracion.desde(MapaTemporadas.desde_texto("1: 1-24\n2: 25-48\n3: 49-"), [(1, n) for n in range(1, 61)])
    descarga = tmp_path / "dl" / "Boticaria S03E06 1080p"
    descarga.mkdir(parents=True)
    with open(descarga / "Los diarios de la boticaria S03E06 1080p.mkv", "wb") as fh:
        fh.truncate(60 * 1024**2)
    destino = DestinoObra("serie", str(tmp_path / "Series"), "Los diarios de la boticaria", 2023, 220542,
                          temporada=1, episodios=[54])

    def parsear(nombre):
        i = num.a_tmdb(parsear_release(nombre))
        return i.temporadas, i.episodios

    [h] = importar(descarga, destino, "WEBDL-1080p", parsear, oficial=num.oficial)
    assert (h.temporada, h.episodio) == (1, 54)
    assert h.destino.parent.name == "Season 03" and "S03E06" in h.destino.name


def test_carpeta_de_temporada_respeta_lo_que_hay_en_disco(tmp_path):
    from sparrow.descargas.importacion import carpeta_temporada

    serie = tmp_path / "Boticaria"
    (serie / "Season 3").mkdir(parents=True)
    (serie / "Season 1").mkdir()
    assert carpeta_temporada(serie, 3, "Season 03") == "Season 3"      # la existente
    assert carpeta_temporada(serie, 4, "Season 04") == "Season 4"      # misma convención, sin ceros
    otra = tmp_path / "Otra"
    (otra / "Temporada 01").mkdir(parents=True)
    assert carpeta_temporada(otra, 2, "Season 02") == "Temporada 02"
    (otra / "Specials").mkdir()
    assert carpeta_temporada(otra, 0, "Season 00") == "Specials"
    plana = tmp_path / "Plana"
    plana.mkdir()
    (plana / "Plana S01E01.mkv").write_bytes(b"x")
    assert carpeta_temporada(plana, 1, "Season 01") is None              # vídeos sueltos: al lado
    assert carpeta_temporada(tmp_path / "Nueva", 1, "Season 01") == "Season 01"


def test_importar_reutiliza_season_3_de_sonarr(tmp_path):
    from sparrow.catalogo.numeracion import MapaTemporadas
    from sparrow.catalogo.parser import parsear_release
    from sparrow.descargas.importacion import DestinoObra, importar
    from sparrow.indexadores.numeracion_obra import Numeracion

    num = Numeracion.desde(MapaTemporadas.desde_texto("1: 1-24\n2: 25-48\n3: 49-"), [(1, n) for n in range(1, 61)])
    serie = tmp_path / "Series" / "Los diarios de la boticaria (2023)"
    (serie / "Season 3").mkdir(parents=True)
    (serie / "Los diarios de la boticaria - S03E01.mkv").write_bytes(b"x")
    descarga = tmp_path / "dl" / "Boticaria S03E06"
    descarga.mkdir(parents=True)
    with open(descarga / "Los diarios de la boticaria S03E06 1080p.mkv", "wb") as fh:
        fh.truncate(60 * 1024**2)
    destino = DestinoObra("serie", str(tmp_path / "Series"), "Los diarios de la boticaria", 2023, 220542,
                          temporada=1, episodios=[54], carpeta="Los diarios de la boticaria (2023)")

    def parsear(nombre):
        i = num.a_tmdb(parsear_release(nombre))
        return i.temporadas, i.episodios

    [h] = importar(descarga, destino, "", parsear, oficial=num.oficial)
    assert h.destino.parent == serie / "Season 3" and "S03E06" in h.destino.name


# --- Pack de respaldo: índices queridos e importación que omite existentes ---
def test_indices_queridos_solo_los_que_faltan_y_sus_subs():
    from sparrow.catalogo import parsear_release
    from sparrow.descargas.cliente import FicheroTorrent
    from sparrow.descargas.parcial import indices_queridos

    def f(i, nombre):
        return FicheroTorrent(indice=i, nombre=nombre, tamano=100, progreso=0.0, querido=True)

    ficheros = [
        f(0, "Tulsa King S02/Tulsa.King.S02E09.1080p.WEB-DL.Castellano.mkv"),
        f(1, "Tulsa King S02/Tulsa.King.S02E10.1080p.WEB-DL.Castellano.mkv"),
        f(2, "Tulsa King S02/Tulsa.King.S02E10.1080p.WEB-DL.Castellano.es.srt"),
        f(3, "Tulsa King S02/Tulsa.King.S02E09.1080p.WEB-DL.Castellano.es.srt"),
        f(4, "Tulsa King S02/sample.mkv"),
        f(5, "Tulsa King S02/Tulsa.King.S01E10.1080p.WEB-DL.Castellano.mkv"),  # otra temporada
        f(6, "Tulsa King S02/Subs/Tulsa.King.S02E10.1080p.WEB-DL.Castellano.en.srt"),
    ]
    assert indices_queridos(ficheros, 2, [10], parsear_release) == [1, 2, 6]
    assert indices_queridos(ficheros, 2, [9, 10], parsear_release) == [0, 1, 2, 3, 6]
    assert indices_queridos(ficheros, 2, [7], parsear_release) == []


def test_indices_queridos_absoluto_y_doble_episodio():
    from sparrow.catalogo import parsear_release
    from sparrow.descargas.cliente import FicheroTorrent
    from sparrow.descargas.parcial import indices_queridos

    def f(i, nombre):
        return FicheroTorrent(indice=i, nombre=nombre, tamano=100, progreso=0.0, querido=True)

    ficheros = [f(0, "Serie - 09.mkv"), f(1, "Serie - 10.mkv"),
                f(2, "Serie.S02E09E10.1080p.mkv")]
    # El absoluto 10 casa con el episodio buscado; el doble 9-10 también lo contiene.
    assert indices_queridos(ficheros, 2, [10], parsear_release) == [1, 2]


def test_importar_pack_omite_existentes_sin_abortar(tmp_path):
    dl = tmp_path / "dl" / "Serie S01"
    for e in (1, 2, 3):
        _video(dl / f"Serie.S01E0{e}.mkv")
    # El E02 ya está en la biblioteca (otro inodo, de una descarga anterior).
    destino_previo = tmp_path / "Series/Serie (1990) {tmdb-77}/Season 01/Serie - S01E02.mkv"
    _video(destino_previo, tam=61 * 1024**2)
    obra = DestinoObra("serie", str(tmp_path / "Series"), "Serie", 1990, 77, temporada=1, episodios=[2, 3])

    def parsear(n):
        import re
        m = re.search(r"S(\d+)E(\d+)", n)
        return [int(m[1])], [int(m[2])]

    hechos = importar(dl, obra, "", parsear, omitir_existentes=True)
    por_episodio = {h.episodio: h for h in hechos}
    assert por_episodio[2].omitido and por_episodio[2].destino == destino_previo
    assert not por_episodio[3].omitido
    assert por_episodio[3].destino.exists()
    # El fichero previo no se ha tocado.
    assert destino_previo.stat().st_size == 61 * 1024**2
    # Sin omitir_existentes sigue abortando como siempre.
    with pytest.raises(ErrorImportacion, match="Ya existe otro fichero"):
        importar(dl, obra, "", parsear)
