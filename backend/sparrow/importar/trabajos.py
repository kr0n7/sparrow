"""Escaneo periódico de la biblioteca en disco.

Sparrow solo conocía lo que él descargaba o lo importado de Sonarr/Radarr:
una obra preexistente en Jellyfin salía como «Pedir». Este trabajo recorre
las raíces configuradas (películas, series e infantiles) y registra lo que
falta. La identificación manda Jellyfin (su mapa ruta -> TMDB se sincroniza
antes); el disco solo se adivina para lo que Jellyfin aún no ha visto.
"""
from __future__ import annotations

from sparrow import ajustes_app
from sparrow.catalogo import dependencias
from sparrow.jobs import Contexto, periodico

from .jellyfin import leer_biblioteca
from .nucleo import Importador, Opciones


@periodico("biblioteca.escaneo", cada_segundos=6 * 3600)
async def escaneo(ctx: Contexto, payload: dict) -> dict:
    async with ctx.sesion() as s:
        raices = await ajustes_app.leer(s, "importacion.raices") or {}
        pelis = list(dict.fromkeys(r for r in (raices.get("pelicula"), raices.get("infantil_pelicula")) if r))
        series = list(dict.fromkeys(r for r in (raices.get("serie"), raices.get("infantil_serie")) if r))
        # Jellyfin manda en identificación: su mapa ruta -> TMDB se registra
        # antes de escanear disco, que solo juzga lo que Jellyfin no ha visto.
        cfg_jellyfin = await ajustes_app.leer(s, "jellyfin") or {}
        items_jellyfin, error_jellyfin = [], None
        if cfg_jellyfin.get("url"):
            try:
                items_jellyfin = await leer_biblioteca(cfg_jellyfin)
            except Exception as e:  # sin Jellyfin se escanea disco como antes
                error_jellyfin = str(e)
        inf = await Importador(s, dependencias.catalogo_global(),
                               Opciones(escanear_peliculas=pelis, escanear_series=series,
                                        jellyfin=items_jellyfin)).ejecutar()
        # La lista completa queda en el resultado del trabajo: registro
        # revisable de lo no casado y de lo casado por confianza.
        return {"disco": inf.disco, "peliculas": inf.peliculas, "series": inf.series,
                "jellyfin": inf.jellyfin, "error_jellyfin": error_jellyfin,
                "no_reconocidos": inf.no_reconocidos,
                "casados_confianza": inf.casados_confianza}
