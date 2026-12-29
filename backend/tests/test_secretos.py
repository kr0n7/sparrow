"""Fichero de secretos ilegible: error claro y accionable, no PermissionError crudo.

Caso real: secretos.toml con chmod 600 en el host pero propietario distinto
del PUID/PGID del contenedor; la app no puede leerlo y el trabajo
catalogo.recomendaciones fallaba con un traceback PermissionError en la GUI.
"""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from sparrow import secretos


@pytest.fixture
def sin_cache(monkeypatch):
    monkeypatch.setattr(secretos, "_cache", None)
    yield
    secretos._cache = None


def _apuntar_a(monkeypatch, ruta: Path):
    monkeypatch.setattr(secretos, "ajustes", lambda: SimpleNamespace(secretos=str(ruta)))


def test_sin_permiso_error_claro(tmp_path, monkeypatch, sin_cache):
    ruta = tmp_path / "secretos.toml"
    ruta.write_text('[tmdb]\ntoken = "x"\n', "utf-8")
    _apuntar_a(monkeypatch, ruta)

    def denegado(self, *args, **kwargs):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "read_text", denegado)
    with pytest.raises(secretos.SecretosSinPermiso) as exc:
        secretos.cargar()
    assert not isinstance(exc.value, PermissionError)
    mensaje = str(exc.value)
    assert str(ruta) in mensaje
    assert "chown" in mensaje and "PUID" in mensaje
    assert "644" in mensaje  # avisa de no abrirlo a todo el mundo


@pytest.mark.skipif(os.getuid() == 0, reason="root lee aunque el fichero sea 000")
def test_sin_permiso_fichero_000(tmp_path, monkeypatch, sin_cache):
    ruta = tmp_path / "secretos.toml"
    ruta.write_text('[tmdb]\ntoken = "x"\n', "utf-8")
    ruta.chmod(0o000)
    _apuntar_a(monkeypatch, ruta)
    with pytest.raises(secretos.SecretosSinPermiso):
        secretos.cargar()


def test_ausente_sigue_siendo_vacio(tmp_path, monkeypatch, sin_cache):
    _apuntar_a(monkeypatch, tmp_path / "no-existe.toml")
    monkeypatch.setattr(secretos, "RUTA_ANTIGUA", tmp_path / "tampoco.toml")
    assert secretos.cargar() == {}
