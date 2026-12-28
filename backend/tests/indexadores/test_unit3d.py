"""Adaptador UNIT3D genérico con respuestas inventadas."""
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from sparrow.indexadores.base import ErrorLogin
from sparrow.indexadores.http import ClienteIndexador
from sparrow.indexadores.huella import construir_huella
from sparrow.indexadores.modelos import ConfigIndexador, Consulta, Origen
from sparrow.indexadores.sesiones import SesionesEnMemoria
from sparrow.indexadores.unit3d import Unit3D, keywords
from tests.indexadores.falsos import Grabadora, ReservarFalso, sin_espera

RESPUESTA = {"data": [
    {"attributes": {
        "name": "Serie Ejemplo T01 1080p WEB-DL Castellano", "size": 1000000000,
        "seeders": 9, "leechers": 1, "times_completed": 20, "category_id": 2,
        "created_at": "2026-12-10T00:00:00Z", "freeleech": "50%", "double_upload": False,
        "featured": False, "num_file": 8, "files": [],
        "download_link": "https://tracker.example/download/1",
        "details_link": "https://tracker.example/torrents/1",
        "tmdb_id": 1234, "imdb_id": 98765, "tvdb_id": None}},
    {"attributes": {
        "name": "Pelicula Ejemplo", "size": 2000000000,
        "seeders": 5, "leechers": 0, "times_completed": 7, "category_id": 1,
        "created_at": "2026-12-09T00:00:00Z", "freeleech": "0%", "double_upload": True,
        "featured": True, "num_file": 1,
        "files": [{"name": "Pelicula.Ejemplo.2020.1080p.Castellano.mkv"}],
        "download_link": "https://tracker.example/download/2",
        "details_link": "https://tracker.example/torrents/2",
        "tmdb_id": 5678, "imdb_id": None, "tvdb_id": None}},
]}


def montar(responder, **kw):
    cfg = ConfigIndexador(id=1, nombre="Mi UNIT3D", tipo="unit3d",
                          url_base="https://tracker.example/",
                          ajustes={"seed_minimo_segundos": 345600},
                          secretos={"token": "SECRETO"})
    g, res = Grabadora(responder), ReservarFalso(**kw)
    cli = ClienteIndexador(cfg, construir_huella(cfg), res, SesionesEnMemoria(),
                           transporte=g.transporte(), dormir=sin_espera)
    return Unit3D(cfg, cli), g, res


def ok_json(req):
    return httpx.Response(200, json=RESPUESTA)


def test_keywords():
    assert keywords(Consulta(texto="Mr.Robot", temporada=1, episodio=2)) == "Mr Robot S01E02"
    assert keywords(Consulta(temporada=3)) == "S03"
    assert keywords(Consulta()) == ""


async def test_peticion_api_unit3d():
    a, g, res = montar(ok_json)
    out = await a.buscar(Consulta(tmdb_id=1234, temporada=1, episodio=2, categorias=["2"]))
    req = g.peticiones[0]
    partes = urlsplit(str(req.url))
    assert partes.path == "/api/torrents/filter"
    assert parse_qsl(partes.query) == [
        ("categories[]", "2"), ("name", "S01E02"), ("seasonNumber", "1"),
        ("episodeNumber", "2"), ("tmdbId", "1234"), ("sortField", "created_at"),
        ("sortDirection", "desc"), ("perPage", "100"),
    ]
    assert req.headers["authorization"] == "Bearer SECRETO"
    assert req.headers["user-agent"].startswith("Sparrow/")
    assert "cookie" not in req.headers and "referer" not in req.headers
    assert [(l.tipo, l.origen, l.codigo_http) for l in res.llamadas] == [("consulta", "busqueda", 200)]
    assert len(out) == 2


async def test_parseo_resultados():
    a, _, _ = montar(ok_json)
    r1, r2 = await a.buscar(Consulta(texto="x"))
    assert r1.titulo == "Serie Ejemplo T01 1080p WEB-DL Castellano"
    assert r1.factor_descarga == 0.5 and r1.imdb_id == "tt0098765" and r1.tvdb_id is None
    assert r1.fecha.year == 2026 and r1.seed_minimo_segundos == 345600
    assert r2.titulo.startswith("Pelicula.Ejemplo.2020")
    assert (r2.factor_descarga, r2.factor_subida) == (0.0, 2.0)


async def test_rss_y_token_rechazado():
    a, _, res = montar(ok_json)
    await a.rss()
    assert res.llamadas[0].tipo == "rss"
    a, _, res = montar(lambda r: httpx.Response(401))
    with pytest.raises(ErrorLogin):
        await a.buscar(Consulta(texto="x"))
    assert res.llamadas[0].codigo_http == 401


async def test_grab_y_presupuesto():
    def resp(req):
        if "download" in req.url.path:
            return httpx.Response(200, content=b"d8:announce...e")
        return ok_json(req)

    a, g, res = montar(resp, max_grabs=1)
    r1, r2 = await a.buscar(Consulta(texto="x"))
    d = await a.descargar(r1, Origen.PETICION)
    assert d.torrent.startswith(b"d")
    with pytest.raises(Exception):
        await a.descargar(r2, Origen.PETICION)
    assert len(g.peticiones) == 2
