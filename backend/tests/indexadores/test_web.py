"""Motor web genérico con plantillas inventadas (sin sitios predefinidos)."""
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from sparrow.indexadores import web
from sparrow.indexadores.base import ErrorLogin
from sparrow.indexadores.http import ClienteIndexador
from sparrow.indexadores.huella import HuellaIncompleta, construir_huella
from sparrow.indexadores.modelos import ConfigIndexador, Consulta, Origen, PerfilHuella
from sparrow.indexadores.sesiones import SesionesEnMemoria
from sparrow.indexadores.web import MotorWeb
from tests.indexadores.falsos import Grabadora, ReservarFalso, sin_espera

# Plantilla de un tracker inventado, tal como la pegaría un usuario en la GUI.
PLANTILLA = {
    "nombre": "Tracker Ejemplo",
    "login": {"modo": "post", "ruta": "login.php",
              "campos": {"uid": "{usuario}", "pwd": "{password}"},
              "prueba": {"ruta": "index.php", "selector": "form[name=salir]"}},
    "busqueda": {"ruta": "buscar.php", "posicion_categorias": 1,
                 "parametros": [["page", "torrents"], ["active", "0"], ["search", "{texto}"]],
                 "parametros_freeleech": [["active", "3"]],
                 "filtros_texto": [[r"\bS0(\d)E0(\d)\b", r" 0\1  0\2 "]]},
    "categorias": {"modo": "unir", "clave": "category", "separador": ";",
                   "por_tipo": {"pelicula": ["10"], "serie": ["20"]}},
    "filas": "table.resultados tr.fila",
    "titulo": {"selector": "a.titulo"},
    "descarga": {"selector": "a.descargar", "atributo": "href"},
    "detalles": {"selector": "a.titulo", "atributo": "href"},
    "tamano": {"selector": "td.tamano"},
    "seeders": {"selector": "td.seeders"},
    "leechers": {"selector": "td.leechers"},
    "grabs": {"selector": "td.grabs"},
    "categoria": {"selector": "td.cat a", "atributo": "href", "parametro_url": "cat"},
    "fecha": {"selector": "td.fecha"},
    "formato_fecha": "%d/%m/%Y",
    "zona_fecha": "+01:00",
    "factor_descarga": {"casos": [["span.free", 0.0]], "defecto": 1.0},
    "factor_subida": {"casos": [["span.doble", 2.0]], "defecto": 1.0},
}

HTML = """<html><form name="salir"></form><table class="resultados">
<tr class="fila"><td class="cat"><a href="buscar.php?cat=20">Series</a></td>
<td><a class="titulo" href="ficha.php?id=abc">Serie Ejemplo T01 [1x01] 1080p Castellano</a> <span class="free">free</span></td>
<td><a class="descargar" href="descargar.php?id=abc">bajar</a></td>
<td class="fecha">10/12/2026</td><td class="tamano">1,37 GB</td>
<td class="grabs">15</td><td class="seeders">7</td><td class="leechers">2</td></tr>
<tr class="fila"><td class="cat"><a href="buscar.php?cat=10">Cine</a></td>
<td><a class="titulo" href="ficha.php?id=def">Pelicula Ejemplo 2020 1080p</a> <span class="doble">x2</span></td>
<td><a class="descargar" href="descargar.php?id=def">bajar</a></td>
<td class="fecha">09/12/2026</td><td class="tamano">4200,5 MB</td>
<td class="grabs">3</td><td class="seeders">4</td><td class="leechers">1</td></tr>
</table></html>"""


def montar(responder, plantilla=None, ajustes_extra=None, **cfg_kw):
    ajustes = {"plantilla": plantilla or PLANTILLA, **(ajustes_extra or {})}
    cfg = ConfigIndexador(id=2, nombre="Tracker Ejemplo", tipo="manual",
                          url_base="https://tracker.example/", ajustes=ajustes,
                          secretos={"usuario": "ana", "password": "pw"}, **cfg_kw)
    g, res, ses = Grabadora(responder), ReservarFalso(), SesionesEnMemoria()
    cli = ClienteIndexador(cfg, construir_huella(cfg), res, ses,
                           transporte=g.transporte(), dormir=sin_espera)
    return MotorWeb(cfg, cli), g, res, ses


def responder(req):
    if req.method == "POST":
        return httpx.Response(302, headers={"location": "index.php", "set-cookie": "uid=1; path=/"})
    if "uid=1" not in req.headers.get("cookie", ""):
        return httpx.Response(302, headers={"location": "login.php"})
    return httpx.Response(200, text=HTML, headers={"content-type": "text/html"})


@pytest.fixture(autouse=True)
def limpiar_cache():
    web._CACHE.clear()


def test_texto_con_filtros_de_la_plantilla():
    a, *_ = montar(responder)
    assert a.texto_busqueda(Consulta(texto="Serie Ejemplo", temporada=1, episodio=1)) == "Serie Ejemplo  01  01 "


async def test_login_y_busqueda_con_plantilla_manual():
    a, g, res, ses = montar(responder)
    out = await a.buscar(Consulta(texto="Serie Ejemplo", categorias=["20"]))
    login, *_, busq = g.peticiones
    assert login.method == "POST" and str(login.url) == "https://tracker.example/login.php"
    assert dict(parse_qsl(login.content.decode())) == {"uid": "ana", "pwd": "pw"}
    assert parse_qsl(urlsplit(str(busq.url)).query, keep_blank_values=True) == [
        ("page", "torrents"), ("category", "20;"), ("active", "0"), ("search", "Serie Ejemplo"),
    ]
    # Sparrow se presenta como Sparrow, nunca como otro programa.
    assert busq.headers["user-agent"].startswith("Sparrow/")
    assert ses.leer(2) == {"uid": "1"}
    assert len(out) == 2
    r1, r2 = out
    assert r1.categoria == "20" and r1.tamano == int(1.37 * 1024**3)
    assert (r1.seeders, r1.leechers, r1.grabs) == (7, 2, 15)
    assert r1.factor_descarga == 0.0 and r2.factor_subida == 2.0
    assert r1.enlace_descarga == "https://tracker.example/descargar.php?id=abc"
    assert r1.fecha.isoformat() == "2026-12-10T00:00:00+01:00"


async def test_freeleech_usa_parametros_de_la_plantilla():
    a, g, *_ = montar(responder, ajustes_extra={"freeleech": True})
    await a.buscar(Consulta(texto="x"))
    assert ("active", "3") in parse_qsl(urlsplit(str(g.peticiones[-1].url)).query)


async def test_relogin_si_la_sesion_caduca():
    a, g, res, ses = montar(responder)
    ses.guardar(2, {"uid": "viejo"})
    out = await a.buscar(Consulta(texto="x"))
    assert len(out) == 2
    assert [l.tipo for l in res.llamadas] == ["consulta", "login", "consulta"]


# ---- login por formulario, perfil identificado, caché ----

PLANTILLA_FORM = {
    "nombre": "Foro Ejemplo",
    "login": {"modo": "formulario", "ruta": "entrar",
              "campos": {"username": "{usuario}", "password": "{password}", "remember": "yes"},
              "prueba": {"ruta": "", "selector": "#barra-usuario"}},
    "busqueda": {"ruta": "buscar", "texto_episodio": False,
                 "parametros": [["search", "{texto}"]], "posicion_categorias": 0},
    "categorias": {"modo": "repetir", "clave": "c{id}", "valor": "1"},
    "filas": "table.lista tr.fila",
    "titulo": {"selector": "a.titulo"},
    "titulo_extra": {"selector": "span.grupo"},
    "descarga": {"selector": "a.titulo", "atributo": "href",
                 "regex": [[r"ficha\.php\?id=(\d+)", r"descargar.php?torrent=\1"]]},
    "detalles": {"selector": "a.titulo", "atributo": "href"},
    "tamano": {"selector": "td.tamano"},
    "seeders": {"selector": "td.seeders"},
    "leechers": {"selector": "td.leechers"},
    "grabs": {"selector": "td.grabs"},
    "fecha": {"selector": "td.fecha"},
    "formato_fecha": "hace",
    "ritmo": {"rss": False, "cache_minutos": 30},
}
LOGIN_HTML = """<html><form action="entrar" method="post">
<input name="token" value="k123"><input name="username"><input name="password"></form></html>"""
BUSCAR_HTML = """<html><div id="barra-usuario">hola</div><table class="lista">
<tr class="fila"><td><a class="titulo" href="ficha.php?id=9">Serie Ejemplo T02</a> <span class="grupo">Grupo X</span></td>
<td class="fecha">hace 3 horas</td><td class="tamano">4,5 GB</td>
<td class="grabs">30</td><td class="seeders">5</td><td class="leechers">1</td></tr>
</table></html>"""


def montar_form(responder_f, cookie_modo=False):
    pl = {**PLANTILLA_FORM, "login": dict(PLANTILLA_FORM["login"])}
    if cookie_modo:
        pl["login"]["modo"] = "cookie"
    return montar(responder_f, plantilla=pl, perfil=PerfilHuella.IDENTIFICADO)


def responder_form(req):
    if req.method == "GET" and req.url.path == "/entrar":
        return httpx.Response(200, text=LOGIN_HTML, headers={"content-type": "text/html"})
    if req.method == "POST":
        return httpx.Response(200, text="ok", headers={"set-cookie": "sid=1; path=/"})
    return httpx.Response(200, text=BUSCAR_HTML, headers={"content-type": "text/html"})


async def test_formulario_huella_y_cache():
    a, g, res, _ = montar_form(responder_form)
    assert a.admite_rss is False
    out = await a.buscar(Consulta(texto="Serie", categorias=["1"], origen=Origen.PETICION))
    get_form, post, busq = g.peticiones
    datos = dict(parse_qsl(post.content.decode()))
    assert datos["token"] == "k123" and datos["username"] == "ana" and datos["remember"] == "yes"
    assert busq.headers["user-agent"].startswith("Sparrow/")
    assert parse_qsl(urlsplit(str(busq.url)).query) == [("c1", "1"), ("search", "Serie")]
    r = out[0]
    assert r.titulo == "Serie Ejemplo T02 [Grupo X]"
    assert r.enlace_descarga == "https://tracker.example/descargar.php?torrent=9"
    assert (r.seeders, r.leechers, r.grabs) == (5, 1, 30) and r.fecha is not None
    await a.buscar(Consulta(texto="Serie", categorias=["1"], origen=Origen.PETICION))
    assert len(g.peticiones) == 3  # segunda vez, de la caché


async def test_cookie_caducada():
    a, g, *_ = montar_form(
        lambda req: httpx.Response(200, text="<html>login</html>",
                                   headers={"content-type": "text/html"}),
        cookie_modo=True)
    a.cfg.secretos["cookie"] = "sid=abc"
    with pytest.raises(ErrorLogin):
        await a.buscar(Consulta(texto="x"))
    assert len(g.peticiones) == 1


async def test_probar_son_tres_peticiones():
    a, g, res, _ = montar_form(responder_form)
    resumen = await a.probar()
    assert resumen.startswith("OK: 1 filas, 1 con tamaño y seeders")
    assert [l.tipo for l in res.llamadas] == ["login", "login", "prueba"]


def test_perfil_usuario_exige_cabeceras():
    cfg = ConfigIndexador(id=4, nombre="x", tipo="manual", url_base="https://x/",
                          perfil=PerfilHuella.USUARIO)
    with pytest.raises(HuellaIncompleta):
        construir_huella(cfg)
    cfg.cabeceras = {"User-Agent": "Mozilla/5.0 X", "Accept-Language": "es-ES,es;q=0.9"}
    h = construir_huella(cfg)
    assert h.referer == "https://x/" and h.jitter_segundos > 0 and "Accept" in h.cabeceras


def test_fecha_relativa_y_tamano():
    from datetime import datetime, timedelta, timezone

    from sparrow.indexadores.util import parse_hace, parse_tamano

    ahora = datetime(2026, 12, 15, 20, 0, tzinfo=timezone.utc)
    assert parse_hace("4h57m", ahora) == ahora - timedelta(hours=4, minutes=57)
    assert parse_hace("2d 3h", ahora) == ahora - timedelta(days=2, hours=3)
    assert parse_tamano("41,03 MB") == int(41.03 * 1024**2)


def test_fabrica_solo_tipos_genericos():
    from sparrow.indexadores.fabrica import TIPOS, crear_adaptador
    from sparrow.indexadores.unit3d import Unit3D

    assert set(TIPOS) == {"manual", "unit3d"}
    cfg = ConfigIndexador(id=5, nombre="Mi sitio", tipo="unit3d",
                          url_base="https://tracker.example/", secretos={"token": "T"})
    assert isinstance(crear_adaptador(cfg, ReservarFalso(), SesionesEnMemoria(), transporte=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": []}))), Unit3D)
    cfg.tipo = "inventado"
    with pytest.raises(ValueError):
        crear_adaptador(cfg, ReservarFalso(), SesionesEnMemoria(), transporte=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": []})))
