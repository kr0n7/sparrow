"""Huella HTTP por indexador. Sparrow se presenta como Sparrow.

identificado (por defecto): User-Agent `Sparrow/<versión> (+bajo demanda)`
  (las cabeceras del indexador pueden sustituirlo), cabeceras mínimas y sin
  jitter salvo que ajustes.jitter_segundos diga otra cosa. El ritmo lo ponen
  el presupuesto y, en plantillas web, ritmo.rss/cache_minutos.

usuario: cabeceras de navegador que se configuran en la GUI (User-Agent y
  Accept-Language obligatorios), Referer de la propia web y ritmo conservador
  (jitter antes de cada petición y presupuestos bajos). No ejecuta JS, no baja
  recursos, no iguala TLS de navegador ni resuelve captchas.
"""
from __future__ import annotations

from dataclasses import dataclass

from .modelos import ConfigIndexador, PerfilHuella


class HuellaIncompleta(Exception):
    """Falta un dato de la huella; no se hace la petición."""


# Presupuestos por defecto por perfil: gobernador.PRESUPUESTO_DEFECTO (núcleo).
JITTER_USUARIO_SEGUNDOS = 25.0
JITTER_IDENTIFICADO_SEGUNDOS = 0.0


def version_app() -> str:
    try:
        from sparrow import __version__  # type: ignore[attr-defined]

        return str(__version__)
    except ImportError:
        return "dev"


def user_agent_identificado() -> str:
    return f"Sparrow/{version_app()} (+bajo demanda)"

CABECERAS_NAVEGADOR_BASE = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Encoding": "gzip, deflate, br",
    "Upgrade-Insecure-Requests": "1",
}
OBLIGATORIAS_USUARIO = ("User-Agent", "Accept-Language")


@dataclass(frozen=True)
class Huella:
    cabeceras: dict[str, str]
    http2: bool
    jitter_segundos: float
    referer: str | None  # Referer por defecto en navegación (perfil usuario)


def construir_huella(cfg: ConfigIndexador) -> Huella:
    if cfg.perfil == PerfilHuella.IDENTIFICADO:
        cab = {"User-Agent": user_agent_identificado(), "Accept-Encoding": "gzip, br"}
        cab.update(cfg.cabeceras)
        return Huella(
            cabeceras=cab,
            http2=True,
            jitter_segundos=float(cfg.ajustes.get("jitter_segundos", JITTER_IDENTIFICADO_SEGUNDOS)),
            referer=None,
        )

    faltan = [c for c in OBLIGATORIAS_USUARIO if not cfg.cabeceras.get(c)]
    if faltan:
        raise HuellaIncompleta(f"Perfil usuario sin cabeceras obligatorias: {', '.join(faltan)}")
    cabeceras = dict(CABECERAS_NAVEGADOR_BASE)
    cabeceras.update(cfg.cabeceras)
    return Huella(
        cabeceras=cabeceras,
        http2=True,
        jitter_segundos=float(cfg.ajustes.get("jitter_segundos", JITTER_USUARIO_SEGUNDOS)),
        referer=cfg.url_base,
    )
