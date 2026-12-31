"""Escaneo periódico de la biblioteca en disco.

Sparrow solo conocía lo que él descargaba o lo importado de Sonarr/Radarr:
una obra preexistente en Jellyfin salía como «Pedir». Este trabajo recorre
las raíces configuradas (películas, series e infantiles) y registra lo que
falta, con el mismo criterio conservador del importador.
"""
from __future__ import annotations

from sparrow import ajustes_app
from sparrow.catalogo import dependencias
from sparrow.jobs import Contexto, periodico

from .nucleo import Importador, Opciones


@periodico("biblioteca.escaneo", cada_segundos=6 * 3600)
async def escaneo(ctx: Contexto, payload: dict) -> dict:
    async with ctx.sesion() as s:
        raices = await ajustes_app.leer(s, "importacion.raices") or {}
        pelis = list(dict.fromkeys(r for r in (raices.get("pelicula"), raices.get("infantil_pelicula")) if r))
        series = list(dict.fromkeys(r for r in (raices.get("serie"), raices.get("infantil_serie")) if r))
        inf = await Importador(s, dependencias.catalogo_global(),
                               Opciones(escanear_peliculas=pelis, escanear_series=series)).ejecutar()
        # La lista completa queda en el resultado del trabajo: registro
        # revisable de lo no casado y de lo casado por confianza.
        return {"disco": inf.disco, "peliculas": inf.peliculas, "series": inf.series,
                "no_reconocidos": inf.no_reconocidos,
                "casados_confianza": inf.casados_confianza}
