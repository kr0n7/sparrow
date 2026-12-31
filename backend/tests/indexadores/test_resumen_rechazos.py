from types import SimpleNamespace

from sparrow.indexadores.motor import resumen_rechazos


def _ev(titulo, rechazo):
    return (SimpleNamespace(release=SimpleNamespace(titulo=titulo)), SimpleNamespace(rechazo=rechazo), {})


def test_resumen_rechazos_explica_tamano_y_seeders():
    evs = [
        _ev("A", "demasiado grande: 117 MB/min"),
        _ev("B", "demasiado grande: 192 MB/min"),
        _ev("C", "sin seeders"),
        _ev("D", "no coincide con la obra (título)"),
    ]
    assert resumen_rechazos(evs, 100) == "3 releases vistos: 2 demasiado grandes (el menor 117 MB/min, límite 100), 1 sin seeders"
