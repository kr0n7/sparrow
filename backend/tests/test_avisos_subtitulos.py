"""Fuentes de subtítulos (estado y ajustes) y avisos a Home Assistant."""
from sparrow import avisos
from sparrow.subtitulos.buscador import PROVEEDORES


async def test_subtitulos_estado(admin):
    r = await admin.get("/api/v1/sistema/subtitulos")
    assert r.status_code == 200, r.text
    datos = {p["id"]: p for p in r.json()}
    assert set(datos) == set(PROVEEDORES)
    # Por defecto activas salvo Podnapisi, fuera de servicio (dominio caído).
    assert all(p["activo"] for pid, p in datos.items() if pid != "podnapisi")
    assert datos["podnapisi"]["activo"] is False
    assert datos["podnapisi"]["fuera_de_servicio"] is True
    assert datos["opensubtitlescom"]["fuera_de_servicio"] is False
    os_ = datos["opensubtitlescom"]
    assert os_["requiere_cuenta"] is True and os_["credenciales_configuradas"] is False
    assert os_["limite_diario"] == 20
    assert datos["subtitulamos"]["requiere_cuenta"] is False
    assert datos["subtitulamos"]["credenciales_configuradas"] is None


async def test_subtitulos_requiere_admin(usuario):
    r = await usuario.get("/api/v1/sistema/subtitulos")
    assert r.status_code == 403


async def test_ajuste_proveedores_validacion(admin):
    r = await admin.put("/api/v1/sistema/ajustes/subtitulos.proveedores", json={"valor": ["noexiste"]})
    assert r.status_code == 422
    r = await admin.put("/api/v1/sistema/ajustes/subtitulos.proveedores", json={"valor": "opensubtitlescom"})
    assert r.status_code == 422
    r = await admin.put("/api/v1/sistema/ajustes/subtitulos.proveedores",
                        json={"valor": ["podnapisi", "podnapisi", "gestdown"]})
    assert r.status_code == 200 and r.json()["valor"] == ["podnapisi", "gestdown"]
    datos = {p["id"]: p for p in (await admin.get("/api/v1/sistema/subtitulos")).json()}
    assert datos["podnapisi"]["activo"] is True and datos["opensubtitlescom"]["activo"] is False


async def test_ajustes_avisos_validacion(admin):
    r = await admin.put("/api/v1/sistema/ajustes/avisos.ha_url", json={"valor": "ftp://casa"})
    assert r.status_code == 422
    r = await admin.put("/api/v1/sistema/ajustes/avisos.ha_url", json={"valor": "http://homeassistant.local:8123/"})
    assert r.status_code == 200 and r.json()["valor"] == "http://homeassistant.local:8123"
    r = await admin.put("/api/v1/sistema/ajustes/avisos.ha_activo", json={"valor": "si"})
    assert r.status_code == 422
    r = await admin.put("/api/v1/sistema/ajustes/avisos.ha_activo", json={"valor": False})
    assert r.status_code == 200 and r.json()["valor"] is False


async def test_aviso_probar_desactivado(admin):
    await admin.put("/api/v1/sistema/ajustes/avisos.ha_activo", json={"valor": False})
    r = await admin.post("/api/v1/sistema/avisos/probar")
    assert r.status_code == 200 and r.json()["ok"] is False
    assert "desactivados" in r.json()["detalle"]


async def test_aviso_probar_sin_token(admin):
    # En el entorno de test no hay fichero de token montado: ok=False, sin error 500.
    r = await admin.post("/api/v1/sistema/avisos/probar")
    assert r.status_code == 200 and r.json()["ok"] is False
    assert "token" in r.json()["detalle"]


class _Resp:
    def __init__(self, codigo):
        self.status_code = codigo


class _ClienteFalso:
    codigo = 200
    ultima = None

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers=None, json=None):
        type(self).ultima = (url, headers, json)
        return _Resp(type(self).codigo)


async def test_enviar_aceptado_y_rechazado(monkeypatch):
    monkeypatch.setattr(avisos, "_token", lambda: "token-de-prueba")
    monkeypatch.setattr(avisos.httpx, "AsyncClient", _ClienteFalso)
    _ClienteFalso.codigo = 201
    ok, _ = await avisos.enviar("http://ha.local:8123/", "Título", "Mensaje")
    assert ok is True
    url, headers, cuerpo = _ClienteFalso.ultima
    assert url == "http://ha.local:8123/api/services/notify/mobile_app_iphone_de_javier"
    assert headers["Authorization"] == "Bearer token-de-prueba"
    assert cuerpo == {"title": "Título", "message": "Mensaje"}
    _ClienteFalso.codigo = 500
    ok, detalle = await avisos.enviar("http://ha.local:8123", "Título", "Mensaje")
    assert ok is False and "500" in detalle


async def test_enviar_sin_token_ni_red(monkeypatch):
    monkeypatch.setattr(avisos, "_token", lambda: None)
    ok, detalle = await avisos.enviar("http://127.0.0.1:9", "T", "M")
    assert ok is False and "token" in detalle


class _ClienteDnsFalla:
    """Primera llamada: el nombre mDNS no resuelve. Segunda: HA acepta."""

    llamadas: list[str] = []

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers=None, json=None):
        type(self).llamadas.append(url)
        if len(type(self).llamadas) == 1:
            import socket

            raise avisos.httpx.ConnectError(
                "[Errno -2] Name or service not known"
            ) from socket.gaierror(-2, "Name or service not known")
        return _Resp(200)


async def test_enviar_reintenta_por_puerta_enlace_si_dns_falla(monkeypatch):
    monkeypatch.setattr(avisos, "_token", lambda: "token-de-prueba")
    monkeypatch.setattr(avisos, "_puerta_enlace", lambda: "172.24.0.1")
    monkeypatch.setattr(avisos.httpx, "AsyncClient", _ClienteDnsFalla)
    _ClienteDnsFalla.llamadas = []
    ok, detalle = await avisos.enviar("http://homeassistant.local:8123", "T", "M")
    assert ok is True
    assert _ClienteDnsFalla.llamadas[0].startswith("http://homeassistant.local:8123/")
    assert _ClienteDnsFalla.llamadas[1].startswith("http://172.24.0.1:8123/")
    assert "puerta de enlace" in detalle


class _ClienteRechaza:
    llamadas = 0

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers=None, json=None):
        type(self).llamadas += 1
        raise avisos.httpx.ConnectError("Connection refused")


async def test_enviar_no_reintenta_si_no_es_dns(monkeypatch):
    monkeypatch.setattr(avisos, "_token", lambda: "token-de-prueba")
    monkeypatch.setattr(avisos, "_puerta_enlace", lambda: "172.24.0.1")
    monkeypatch.setattr(avisos.httpx, "AsyncClient", _ClienteRechaza)
    _ClienteRechaza.llamadas = 0
    ok, _ = await avisos.enviar("http://192.168.1.100:8123", "T", "M")
    assert ok is False
    assert _ClienteRechaza.llamadas == 1


def test_puerta_enlace_desde_proc_net_route(tmp_path):
    ruta = tmp_path / "route"
    ruta.write_text(
        "Iface\tDestination\tGateway\tFlags\n"
        "eth0\t00000000\t010018AC\t0003\n"
        "eth0\t000018AC\t00000000\t0001\n"
    )
    assert avisos._puerta_enlace(str(ruta)) == "172.24.0.1"
    assert avisos._puerta_enlace(str(tmp_path / "no-existe")) is None
