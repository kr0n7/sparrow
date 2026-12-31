"""Clientes de descargas: qBittorrent simulado, info-hash, ajustes por cliente y API."""
import hashlib

import httpx
import pytest

from sparrow import secretos
from sparrow.descargas import clientes
from sparrow.descargas.cliente import ErrorCliente, hash_magnet, info_hash
from sparrow.descargas.qbittorrent import QBittorrent
from sparrow.indexadores import servicio
from sparrow.models import Cliente


TORRENT = b"d8:announce3:url4:infod4:name1:x6:lengthi5eee"
HASH = hashlib.sha1(b"d4:name1:x6:lengthi5ee").hexdigest()


def test_info_hash_y_magnet():
    assert info_hash(TORRENT) == HASH
    assert hash_magnet("magnet:?xt=urn:btih:ABCDEF0123456789ABCDEF0123456789ABCDEF01&dn=x") == \
        "abcdef0123456789abcdef0123456789abcdef01"
    assert hash_magnet("magnet:?xt=urn:btih:" + "A" * 32) == "00" * 20


class QB:
    def __init__(self):
        self.torrents: list[dict] = []
        self.logins = 0
        self.llamadas: list[str] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        ruta = req.url.path
        self.llamadas.append(ruta)
        if ruta == "/api/v2/auth/login":
            self.logins += 1
            ok = b"password=p" in req.content
            return httpx.Response(200, text="Ok." if ok else "Fails.",
                                  headers={"set-cookie": "SID=abc; path=/"} if ok else {})
        if "SID=abc" not in req.headers.get("cookie", ""):
            return httpx.Response(403)
        if ruta == "/api/v2/app/version":
            return httpx.Response(200, text="v5.0.2")
        if ruta == "/api/v2/app/webapiVersion":
            return httpx.Response(200, text="2.11.2")
        if ruta == "/api/v2/torrents/info":
            hs = req.url.params.get("hashes")
            return httpx.Response(200, json=[t for t in self.torrents if not hs or t["hash"] in hs.split("|")])
        if ruta == "/api/v2/torrents/add":
            self.torrents.append({"hash": HASH, "name": "x", "state": "downloading", "progress": 0.5, "ratio": 0,
                                  "seeding_time": 0, "save_path": "/dl/pelis/", "tags": "sparrow, radarr"})
            return httpx.Response(200, text="Ok.")
        if ruta == "/api/v2/torrents/delete":
            self.torrents = []
            return httpx.Response(200)
        return httpx.Response(404)


async def test_qbittorrent_ciclo():
    qb = QB()
    c = QBittorrent("http://qb:8080/", "u", "p", transporte=httpx.MockTransport(qb))
    assert await c.version() == "v5.0.2 (api 2.11.2)"
    h, dup = await c.anadir(torrent=TORRENT, carpeta="/dl/pelis", etiquetas=["sparrow", "radarr"])
    assert (h, dup) == (HASH, False)
    assert (await c.anadir(torrent=TORRENT))[1] is True  # duplicado: no se vuelve a añadir
    [t] = await c.torrents([HASH])
    assert t.estado == "descargando" and t.carpeta == "/dl/pelis" and t.etiquetas == ["sparrow", "radarr"]
    await c.quitar(HASH, borrar_datos=False)
    assert await c.torrents() == []
    assert qb.logins == 1
    await c.cerrar()


async def test_qbittorrent_credenciales_malas():
    c = QBittorrent("http://qb:8080", "u", "mal", transporte=httpx.MockTransport(QB()))
    with pytest.raises(ErrorCliente, match="Credenciales"):
        await c.version()
    await c.cerrar()


def test_ajustes_de_cliente():
    c = Cliente(nombre="T", tipo="transmission", url="http://t", ajustes={
        "carpeta": "/dl", "categorias": {"serie": {"etiqueta": "sonarr", "carpeta": "/dl/series"}},
        "mapeo_rutas": {"remota": "/dl", "local": "/media/descargas"}})
    a = clientes.ajustes_de(c)
    assert a.categoria("serie") == ("/dl/series", "sonarr")
    assert a.categoria("pelicula") == ("/dl", None)
    assert str(a.a_local("/dl/series/x")) == "/media/descargas/series/x"
    assert str(a.a_local("/otra/x")) == "/otra/x"
    assert a.en_descargas("/dl/series/x", propia=False)
    assert not a.en_descargas("/biblioteca/x", propia=True)
    vacio = clientes.ajustes_de(Cliente(nombre="Q", tipo="qbittorrent", url="http://q", ajustes={}))
    assert vacio.en_descargas("/cualquiera", propia=True) and not vacio.en_descargas("/cualquiera", propia=False)


async def test_sin_cliente_activo(sesion):
    with pytest.raises(ErrorCliente, match="ningún cliente"):
        await clientes.por_defecto(sesion)
    sesion.add_all([Cliente(nombre="B", tipo="transmission", url="http://b", prioridad=30),
                    Cliente(nombre="A", tipo="qbittorrent", url="http://a", prioridad=10),
                    Cliente(nombre="C", tipo="qbittorrent", url="http://c", prioridad=1, activo=False)])
    await sesion.commit()
    assert (await clientes.por_defecto(sesion)).nombre == "A"


async def test_api_clientes(admin, monkeypatch):
    qb = QB()
    monkeypatch.setattr(servicio, "TRANSPORTE", httpx.MockTransport(qb))
    monkeypatch.setattr(secretos, "cargar", lambda recargar=False: {"qb": {"usuario": "u", "password": "p"}})
    tipos = (await admin.get("/api/v1/clientes/tipos")).json()
    assert {t["tipo"] for t in tipos} == {"transmission", "qbittorrent"}
    r = await admin.post("/api/v1/clientes", json={
        "nombre": "qB", "tipo": "qbittorrent", "url": "http://qb:8080", "secreto_ref": "qb",
        "ajustes": {"carpeta": "/dl", "mapeo_rutas": {"remota": "/dl", "local": "/media/dl"}}})
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["secreto_presente"] is True and c["ajustes"]["carpeta"] == "/dl"
    p = (await admin.post(f"/api/v1/clientes/{c['id']}/probar")).json()
    assert p == {"ok": True, "version": "v5.0.2 (api 2.11.2)", "detalle": None}
    r = await admin.patch(f"/api/v1/clientes/{c['id']}", json={"secreto_ref": "otro"})
    assert r.json()["secreto_presente"] is False
    p = (await admin.post(f"/api/v1/clientes/{c['id']}/probar")).json()
    assert p["ok"] is False and "Credenciales" in p["detalle"]
    r = await admin.post("/api/v1/clientes", json={
        "nombre": "x", "tipo": "deluge", "url": "http://x"})
    assert r.status_code == 422
    assert (await admin.delete(f"/api/v1/clientes/{c['id']}")).status_code == 204
    assert (await admin.get("/api/v1/clientes")).json() == []


async def test_api_carpetas_biblioteca(admin):
    r = (await admin.get("/api/v1/sistema/ajustes/importacion.raices")).json()
    assert r["defecto"] is True and set(r["valor"]) == {"pelicula", "serie"}
    r = await admin.put("/api/v1/sistema/ajustes/importacion.raices",
                        json={"valor": {"pelicula": "/m/pelis/", "serie": "/m/series", "anime_serie": "/m/anime", "anime_pelicula": ""}})
    assert r.status_code == 200 and r.json()["valor"] == {"pelicula": "/m/pelis", "serie": "/m/series", "anime_serie": "/m/anime"}
    assert (await admin.put("/api/v1/sistema/ajustes/importacion.raices",
                            json={"valor": {"pelicula": "rel", "serie": "/s"}})).status_code == 422
    assert (await admin.get("/api/v1/sistema/ajustes/no.existe")).status_code == 404


def test_raiz_anime():
    from sparrow.descargas.importacion import ErrorImportacion, raiz_por_defecto

    # Sin raíz Anime: el anime va por público, infantil o a la del tipo.
    r = {"pelicula": "/p", "serie": "/s", "infantil_serie": "/is",
         "infantil_pelicula": "/ip"}
    assert raiz_por_defecto(r, "serie", anime=True) == "/s"
    assert raiz_por_defecto(r, "serie", anime=True, infantil=True) == "/is"
    assert raiz_por_defecto(r, "pelicula", anime=True) == "/p"
    assert raiz_por_defecto(r, "pelicula", anime=True, infantil=True) == "/ip"
    with pytest.raises(ErrorImportacion):
        raiz_por_defecto({}, "serie")


# --- Selección de ficheros (descarga parcial de packs) ---
class RPCFicheros:
    """Transmission con un pack de 3 ficheros."""

    def __init__(self):
        self.cuerpos = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.headers.get("x-transmission-session-id") != "SID":
            return httpx.Response(409, headers={"X-Transmission-Session-Id": "SID"})
        import json

        c = json.loads(req.content)
        self.cuerpos.append(c)
        if c["method"] == "torrent-add":
            return httpx.Response(200, json={"result": "success", "arguments": {
                "torrent-added": {"hashString": "ABCDEF", "id": 1, "name": "pack"}}})
        if c["method"] == "torrent-get":
            return httpx.Response(200, json={"result": "success", "arguments": {"torrents": [{
                "id": 1, "hashString": "abcdef", "name": "pack", "status": 0, "percentDone": 0.0,
                "uploadRatio": 0, "secondsSeeding": 0, "downloadDir": "/dl", "labels": ["sparrow"],
                "error": 0, "errorString": "",
                "files": [{"name": "pack/S02E09.mkv", "length": 100, "bytesCompleted": 0},
                          {"name": "pack/S02E10.mkv", "length": 200, "bytesCompleted": 50},
                          {"name": "pack/S02E10.srt", "length": 10, "bytesCompleted": 0}],
                "fileStats": [{"wanted": True, "priority": 0, "bytesCompleted": 0},
                              {"wanted": True, "priority": 0, "bytesCompleted": 50},
                              {"wanted": False, "priority": 0, "bytesCompleted": 0}]}]}})
        return httpx.Response(200, json={"result": "success", "arguments": {}})


async def test_transmission_seleccion_de_ficheros():
    from sparrow.descargas.transmission import Transmission

    rpc = RPCFicheros()
    t = Transmission("http://nas:9091/transmission/rpc", "u", "p", transporte=httpx.MockTransport(rpc))
    h, dup = await t.anadir(torrent=b"d4:infoe", carpeta="/dl", pausado=True)
    assert (h, dup) == ("abcdef", False)
    assert rpc.cuerpos[0]["arguments"]["paused"] is True  # pausado: no baja nada antes de seleccionar

    ficheros = await t.ficheros(h)
    assert [(f.indice, f.nombre, f.querido) for f in ficheros] == [
        (0, "pack/S02E09.mkv", True), (1, "pack/S02E10.mkv", True), (2, "pack/S02E10.srt", False)]
    assert ficheros[1].progreso == 0.25

    await t.seleccionar(h, [1, 2])
    ajuste = [c for c in rpc.cuerpos if c["method"] == "torrent-set"][0]
    assert ajuste["arguments"] == {"ids": ["abcdef"], "files-wanted": [1, 2], "files-unwanted": [0]}

    await t.reanudar(h)
    assert rpc.cuerpos[-1] == {"method": "torrent-start", "arguments": {"ids": ["abcdef"]}}
    await t.cerrar()


class QBFicheros(QB):
    def __init__(self, sin_start=False):
        super().__init__()
        self.sin_start = sin_start
        self.cuerpos: list[tuple[str, dict]] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        ruta = req.url.path
        if ruta == "/api/v2/torrents/files":
            self.llamadas.append(ruta)
            if "SID=abc" not in req.headers.get("cookie", ""):
                return httpx.Response(403)
            return httpx.Response(200, json=[
                {"index": 0, "name": "pack/S02E09.mkv", "size": 100, "progress": 0.0, "priority": 1},
                {"index": 1, "name": "pack/S02E10.mkv", "size": 200, "progress": 0.25, "priority": 1},
                {"index": 2, "name": "pack/S02E10.srt", "size": 10, "progress": 0.0, "priority": 0}])
        if ruta in ("/api/v2/torrents/filePrio", "/api/v2/torrents/start", "/api/v2/torrents/resume"):
            self.llamadas.append(ruta)
            if "SID=abc" not in req.headers.get("cookie", ""):
                return httpx.Response(403)
            from urllib.parse import parse_qs

            self.cuerpos.append((ruta, {k: v[0] for k, v in parse_qs(req.content.decode()).items()}))
            if ruta == "/api/v2/torrents/start" and self.sin_start:
                return httpx.Response(404)
            return httpx.Response(200)
        return super().__call__(req)


async def test_qbittorrent_seleccion_de_ficheros():
    qb = QBFicheros()
    c = QBittorrent("http://qb:8080", "u", "p", transporte=httpx.MockTransport(qb))
    await c.anadir(torrent=TORRENT, pausado=True)
    ficheros = await c.ficheros(HASH)
    assert [(f.indice, f.querido, f.progreso) for f in ficheros] == [
        (0, True, 0.0), (1, True, 0.25), (2, False, 0.0)]
    await c.seleccionar(HASH, [1, 2])
    assert qb.cuerpos == [
        ("/api/v2/torrents/filePrio", {"hash": HASH, "id": "0", "priority": "0"}),
        ("/api/v2/torrents/filePrio", {"hash": HASH, "id": "1|2", "priority": "1"}),
    ]
    await c.reanudar(HASH)
    assert qb.cuerpos[-1] == ("/api/v2/torrents/start", {"hashes": HASH})
    await c.cerrar()


async def test_qbittorrent_reanudar_legacy_resume_y_ficheros_sin_metadatos():
    qb = QBFicheros(sin_start=True)
    c = QBittorrent("http://qb:8080", "u", "p", transporte=httpx.MockTransport(qb))
    await c.version()  # login
    await c.reanudar(HASH)  # start da 404 en qBittorrent < 5.0: cae a resume
    assert [r for r, _ in qb.cuerpos] == ["/api/v2/torrents/start", "/api/v2/torrents/resume"]
    await c.cerrar()

    class QBSinMetadatos(QB):
        def __call__(self, req):
            if req.url.path == "/api/v2/torrents/files":
                if "SID=abc" not in req.headers.get("cookie", ""):
                    return httpx.Response(403)
                return httpx.Response(409)  # magnet aún sin metadatos
            return super().__call__(req)

    c = QBittorrent("http://qb:8080", "u", "p", transporte=httpx.MockTransport(QBSinMetadatos()))
    assert await c.ficheros(HASH) == []
    await c.cerrar()
