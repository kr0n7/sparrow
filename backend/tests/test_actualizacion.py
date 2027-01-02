import time

import pytest

from sparrow import actualizacion
from sparrow.models import Ajuste


class SesionFalsa:
    def __init__(self, cache=None):
        self.cache = cache
        self.guardado = None

    async def get(self, modelo, clave):
        return Ajuste(clave=clave, valor=self.cache) if self.cache else None

    async def execute(self, stmt):
        class R:
            def scalar_one(self):
                return 0
        return R()

    async def commit(self):
        pass


def cache(version, sha="bbb", instalada="1.1.1", revision="aaa"):
    return {
        "sha": sha,
        "version": version,
        "comprobado": time.time(),
        "instalada": instalada,
        "revision_instalada": revision,
    }


@pytest.fixture(autouse=True)
def instalada_111(monkeypatch):
    monkeypatch.setattr(actualizacion, "__version__", "1.1.1")
    monkeypatch.setenv("SPARROW_REVISION", "aaa")


@pytest.mark.asyncio
async def test_version_menor_no_avisa_aunque_el_sha_difiera():
    # Caso real 2 ene 2027: caché de la 1.1.0 con la 1.1.1 instalada
    # ofrecía bajar de versión porque el SHA era distinto.
    s = SesionFalsa(cache("1.1.0", sha="c372cb3"))
    e = await actualizacion.estado(s)
    assert e["hay_actualizacion"] is False
    assert e["version_disponible"] is None
    assert e["revision_disponible"] is None


@pytest.mark.asyncio
async def test_version_igual_no_avisa():
    s = SesionFalsa(cache("1.1.1"))
    assert (await actualizacion.estado(s))["hay_actualizacion"] is False


@pytest.mark.asyncio
async def test_version_mayor_avisa():
    s = SesionFalsa(cache("1.1.2"))
    e = await actualizacion.estado(s)
    assert e["hay_actualizacion"] is True
    assert e["version_disponible"] == "1.1.2"
    assert e["revision_disponible"] == "bbb"


@pytest.mark.asyncio
async def test_cache_de_otra_instalacion_se_recomprueba(monkeypatch):
    # Caché generada antes de actualizar (sin instalada/revisión, formato
    # viejo): no se usa; se vuelve a preguntar a GitHub en el acto.
    async def release():
        return "1.1.1", "aaa"

    monkeypatch.setattr(actualizacion, "_ultima_release", release)
    s = SesionFalsa({"sha": "c372cb3", "version": "1.1.0", "comprobado": time.time()})
    e = await actualizacion.estado(s)
    assert e["hay_actualizacion"] is False


@pytest.mark.asyncio
async def test_comprobacion_fallida_no_avisa(monkeypatch):
    async def release():
        return None

    monkeypatch.setattr(actualizacion, "_ultima_release", release)
    s = SesionFalsa({"sha": "bbb", "version": "9.9.9", "comprobado": time.time()})
    assert (await actualizacion.estado(s))["hay_actualizacion"] is False


@pytest.mark.asyncio
async def test_solicitar_version_menor_no_escribe(monkeypatch, tmp_path):
    monkeypatch.setenv("SPARROW_DATA_DIR", str(tmp_path))
    s = SesionFalsa(cache("1.1.0", sha="c372cb3"))
    r = await actualizacion.solicitar(s)
    assert r["ok"] is False
    assert not (tmp_path / "actualizar.solicitud").exists()


@pytest.mark.asyncio
async def test_solicitar_ocupado_no_escribe(monkeypatch, tmp_path):
    monkeypatch.setenv("SPARROW_DATA_DIR", str(tmp_path))

    async def ocupado(_s):
        return True

    monkeypatch.setattr(actualizacion, "ocupado", ocupado)
    s = SesionFalsa(cache("1.1.2"))
    r = await actualizacion.solicitar(s)
    assert r["ok"] is False
    assert not (tmp_path / "actualizar.solicitud").exists()


@pytest.mark.asyncio
async def test_solicitar_escribe_solicitud(monkeypatch, tmp_path):
    monkeypatch.setenv("SPARROW_DATA_DIR", str(tmp_path))
    s = SesionFalsa(cache("1.1.2"))
    r = await actualizacion.solicitar(s)
    assert r["ok"] is True
    assert (tmp_path / "actualizar.solicitud").read_text().strip() == "bbb"
