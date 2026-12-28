"""Indexadores sin sitios predefinidos: tipos genéricos manual/unit3d

Sparrow deja de traer indexadores de sitios concretos. Los que existan con
tipo predefinido se convierten a los mecanismos genéricos:

- 'hdolimpo' (API UNIT3D) pasa a 'unit3d', sin tocar URL ni secretos: sigue
  funcionando igual, con las categorías y el seed mínimo que tuviera en
  ajustes (si no tenía, conviene revisarlos en la GUI).
- 'puntotorrent' y 'unionfansub' (web con plantilla predefinida) pasan a
  'manual'. Su plantilla ya no viene en el código: hay que pegarla en
  ajustes.plantilla desde la GUI de indexadores (ver docs/INDEXADORES.md)
  para que vuelvan a buscar. URL, secretos, prioridad y presupuestos se
  conservan.
- El perfil de huella 'automatismo' (User-Agent de Prowlarr) desaparece:
  Sparrow se presenta como Sparrow. Esos indexadores pasan a 'identificado'
  y se borra el ajuste indexadores.prowlarr_user_agent.

Revision ID: 0008_indexadores_genericos
Revises: 0007_descarga_objetivo
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_indexadores_genericos"
down_revision: str | None = "0007_descarga_objetivo"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(op.f("ck_indexador_perfil_huella"), "indexador",
                       schema="indexadores", type_="check")
    op.execute("UPDATE indexadores.indexador SET perfil_huella = 'identificado' "
               "WHERE perfil_huella = 'automatismo'")
    op.create_check_constraint(op.f("ck_indexador_perfil_huella"), "indexador",
                               "perfil_huella IN ('identificado', 'usuario')", schema="indexadores")
    op.alter_column("indexador", "perfil_huella", schema="indexadores",
                    server_default="identificado")
    op.execute("DELETE FROM sistema.ajuste WHERE clave = 'indexadores.prowlarr_user_agent'")
    op.execute("UPDATE indexadores.indexador SET tipo = 'unit3d' WHERE tipo = 'hdolimpo'")
    op.execute(
        "UPDATE indexadores.indexador SET tipo = 'manual' "
        "WHERE tipo IN ('puntotorrent', 'unionfansub')"
    )


def downgrade() -> None:
    # Sin vuelta atrás fiable: no se sabe qué manual era de cada sitio.
    op.execute("UPDATE indexadores.indexador SET tipo = 'hdolimpo' WHERE tipo = 'unit3d'")
