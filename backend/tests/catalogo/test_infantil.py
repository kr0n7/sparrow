from sparrow.catalogo.modelos import TipoObra
from sparrow.catalogo.servicio import es_infantil, obra_desde_tmdb
from sparrow.descargas.importacion import raiz_por_defecto


NOMBRES = {16: "Animación", 18: "Drama", 10751: "Familia", 10762: "Kids"}


def _peli(cert_es=None, cert_us=None, generos=(10751,), keywords=()):
    resultados = []
    if cert_es is not None:
        resultados.append({"iso_3166_1": "ES", "release_dates": [{"certification": cert_es}]})
    if cert_us is not None:
        resultados.append({"iso_3166_1": "US", "release_dates": [{"certification": cert_us}]})
    return {"genres": [{"id": g, "name": NOMBRES.get(g, "Drama")} for g in generos],
            "release_dates": {"results": resultados},
            "keywords": {"keywords": [{"name": k} for k in keywords]}}


def _serie(rating_es=None, rating_us=None, generos=(10762,), keywords=()):
    resultados = []
    if rating_es is not None:
        resultados.append({"iso_3166_1": "ES", "rating": rating_es})
    if rating_us is not None:
        resultados.append({"iso_3166_1": "US", "rating": rating_us})
    return {"genres": [{"id": g, "name": NOMBRES.get(g, "Drama")} for g in generos],
            "content_ratings": {"results": resultados},
            "keywords": {"results": [{"name": k} for k in keywords]}}


def test_infantil_pelicula_familia_apta():
    assert es_infantil(_peli(cert_es="TP"))
    assert es_infantil(_peli(cert_es="A"))
    # Hasta 7 años inclusive, en las formas que trae TMDB y en la ES-7.
    assert es_infantil(_peli(cert_es="7"))
    assert es_infantil(_peli(cert_es="7i"))
    assert es_infantil(_peli(cert_es="ES-7"))
    assert es_infantil(_peli(cert_es="ES-7i"))
    assert es_infantil(_peli(cert_us="G"))       # sin ES, equivalente US
    assert es_infantil(_peli(cert_us="PG"))
    # TMDB puede traer varias clasificaciones ES por reestreno (Toy Story: Ai y A).
    varias = {"genres": [{"id": 10751, "name": "Familia"}],
              "release_dates": {"results": [{"iso_3166_1": "ES", "release_dates": [
                  {"certification": "Ai"}, {"certification": "A"}]}]}}
    assert es_infantil(varias)


def test_infantil_serie_kids_apta():
    assert es_infantil(_serie(rating_es="TP"))
    assert es_infantil(_serie(rating_es="7"))
    assert es_infantil(_serie(rating_es="ES-7i"))
    assert es_infantil(_serie(rating_us="TV-Y"))
    assert es_infantil(_serie(rating_us="TV-G"))


def test_no_infantil_sin_genero_o_sin_clasificacion_apta():
    assert not es_infantil(_peli(cert_es="TP", generos=(18,)))   # Drama apto no es infantil
    assert not es_infantil(_peli(cert_es="12"))                  # Familia pero no apta
    assert not es_infantil(_peli(cert_es="12", cert_us="PG"))    # manda la española
    assert not es_infantil(_serie(rating_es="16"))
    assert not es_infantil(_peli())                              # sin clasificación, no se marca
    assert not es_infantil({})


def test_drama_religioso_adulto_no_es_infantil():
    # Drama + Familia + ES-7, pero temática religiosa adulta (keywords TMDB).
    assert not es_infantil(_serie(rating_es="7", generos=(18, 10751),
                                  keywords=("christianity", "bible", "faith")))
    assert not es_infantil(_peli(cert_es="ES-7", generos=(18, 10751),
                                 keywords=("jesus christ", "gospel")))
    # La animación con tema bíblico sí es infantil, y «christmas» no es «christ».
    assert es_infantil(_peli(cert_es="7", generos=(16, 18, 10751),
                             keywords=("biblical", "religion")))
    assert es_infantil(_peli(cert_es="TP", generos=(18, 10751),
                             keywords=("christmas", "family relationships")))
    # Sin keywords (ficha antigua o sin clasificar) manda la regla general.
    assert es_infantil(_serie(rating_es="7", generos=(18, 10751)))


def test_ficha_completa_marca_infantil():
    datos = {
        "id": 862, "title": "Toy Story", "original_title": "Toy Story",
        "original_language": "en", "release_date": "1995-11-22",
        "overview": "Juguetes.", "poster_path": None, "backdrop_path": None,
        "popularity": 50.0, "vote_average": 8.0, "runtime": 81,
        "genres": [{"id": 16, "name": "Animación"}, {"id": 10751, "name": "Familia"}],
        "status": "Released", "external_ids": {},
        "alternative_titles": {"titles": []}, "translations": {"translations": []},
        "release_dates": {"results": [
            {"iso_3166_1": "ES", "release_dates": [{"certification": "TP"}]}]},
    }
    obra = obra_desde_tmdb(datos, TipoObra.PELICULA)
    assert obra.infantil is True and obra.anime is False


def test_anime_por_publico():
    # Anime apto pleno sin Familia/Kids: infantil (Digimon, Dr. Slump).
    digimon = _serie(rating_es="TP", generos=(16,))
    digimon["original_language"] = "ja"
    assert es_infantil(digimon)
    # Anime con 7 y sin género familiar: juvenil, a la adulta (Conan).
    conan = _serie(rating_es="ES-7", generos=(16, 80))
    conan["original_language"] = "ja"
    assert not es_infantil(conan)
    # Anime apta pero drama adulto sin Familia: a la adulta (Kaguya).
    kaguya = _peli(cert_es="APTA", generos=(16, 18))
    kaguya["original_language"] = "ja"
    assert not es_infantil(kaguya)
    # Anime 12 aunque lleve Familia: no infantil (Chihiro en TMDB).
    chihiro = _peli(cert_es="12", generos=(16, 10751))
    chihiro["original_language"] = "ja"
    assert not es_infantil(chihiro)


def test_raiz_infantil_sin_raiz_anime():
    r = {"pelicula": "/p", "serie": "/s",
         "infantil_pelicula": "/ip", "infantil_serie": "/is"}
    assert raiz_por_defecto(r, "pelicula", infantil=True) == "/ip"
    assert raiz_por_defecto(r, "serie", infantil=True) == "/is"
    assert raiz_por_defecto(r, "pelicula") == "/p"
    # Sin raíz Anime: el anime infantil va a infantil y el adulto, al tipo.
    assert raiz_por_defecto(r, "serie", anime=True, infantil=True) == "/is"
    assert raiz_por_defecto(r, "serie", anime=True) == "/s"
    # Sin raíz infantil configurada, cae a la del tipo.
    assert raiz_por_defecto({"pelicula": "/p"}, "pelicula", infantil=True) == "/p"
