"""Estrenos de indexadores: deduplicado, orden y caducidad de la foto."""
from datetime import UTC, datetime, timedelta

from sparrow.indexadores.estrenos import caducada, candidatos
from sparrow.indexadores.modelos import ReleaseIndexador


def _r(titulo, fecha):
    return ReleaseIndexador(indexador_id=1, titulo=titulo, enlace_descarga="x", fecha=fecha)


def test_candidatos_deduplica_y_ordena_por_fecha():
    t0 = datetime(2026, 12, 30, tzinfo=UTC)
    items = candidatos([
        ("A", _r("Dune Parte Dos (2024) [BluRay 1080p][Castellano]", t0)),
        ("B", _r("Dune Parte Dos (2024) [WEB-DL 2160p][Castellano]", t0 + timedelta(hours=2))),
        ("A", _r("La Casa De Papel - Temporada 1 [HDTV 720p][Cap.101]", t0 + timedelta(hours=1))),
    ])
    assert len(items) == 2
    assert items[0]["indexador"] == "B"  # el release más reciente de la obra
    assert items[0]["tipo"] == "pelicula" and items[0]["anio"] == 2024
    assert items[1]["tipo"] == "serie"


def test_foto_caduca_a_las_seis_horas():
    ahora = datetime(2026, 12, 31, tzinfo=UTC)
    assert caducada(None, ahora)
    assert caducada({"generado_en": (ahora - timedelta(hours=7)).isoformat()}, ahora)
    assert not caducada({"generado_en": (ahora - timedelta(hours=5)).isoformat()}, ahora)


def test_sin_duplicados_tras_enriquecer_conserva_sin_tmdb():
    from sparrow.indexadores.estrenos import sin_duplicados

    items = [
        {"tipo": "pelicula", "tmdb_id": 42, "titulo": "Obra"},
        {"tipo": "pelicula", "tmdb_id": 42, "titulo": "Obra (otra edición)"},
        {"tipo": "pelicula", "tmdb_id": 0, "titulo": "Nicole Black"},
        {"tipo": "pelicula", "tmdb_id": 0, "titulo": "Palworld"},
        {"tipo": "serie", "tmdb_id": 42, "titulo": "Serie homónima"},
    ]
    salida = sin_duplicados(items)
    assert [i["titulo"] for i in salida] == [
        "Obra", "Nicole Black", "Palworld", "Serie homónima"]
