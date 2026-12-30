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


@pytest.mark.asyncio
async def test_hay_actualizacion_con_cache(monkeypatch):
    monkeypatch.setenv("SPARROW_REVISION", "aaa")
    s = SesionFalsa({"sha": "bbb", "comprobado": time.time()})
    e = await actualizacion.estado(s)
    assert e["hay_actualizacion"] is True
    assert e["revision_disponible"] == "bbb"


@pytest.mark.asyncio
async def test_sin_revision_no_avisa(monkeypatch):
    monkeypatch.delenv("SPARROW_REVISION", raising=False)
    s = SesionFalsa({"sha": "bbb", "comprobado": time.time()})
    assert (await actualizacion.estado(s))["hay_actualizacion"] is False


@pytest.mark.asyncio
async def test_solicitar_ocupado_no_escribe(monkeypatch, tmp_path):
    monkeypatch.setenv("SPARROW_REVISION", "aaa")
    monkeypatch.setenv("SPARROW_DATA_DIR", str(tmp_path))

    async def ocupado(_s):
        return True

    monkeypatch.setattr(actualizacion, "ocupado", ocupado)
    s = SesionFalsa({"sha": "bbb", "comprobado": time.time()})
    r = await actualizacion.solicitar(s)
    assert r["ok"] is False
    assert not (tmp_path / "actualizar.solicitud").exists()


@pytest.mark.asyncio
async def test_solicitar_escribe_solicitud(monkeypatch, tmp_path):
    monkeypatch.setenv("SPARROW_REVISION", "aaa")
    monkeypatch.setenv("SPARROW_DATA_DIR", str(tmp_path))
    s = SesionFalsa({"sha": "bbb", "comprobado": time.time()})
    r = await actualizacion.solicitar(s)
    assert r["ok"] is True
    assert (tmp_path / "actualizar.solicitud").read_text().strip() == "bbb"
