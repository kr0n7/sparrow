"""Marca infantil en la obra: raíz automática para Familia/Kids apta

Como `anime`, `infantil` se deriva de la ficha TMDB al sincronizar
(género Familia/Kids y clasificación apta para todos los públicos) y
decide la carpeta de biblioteca al importar si `importacion.raices`
trae infantil_pelicula/infantil_serie. Las obras ya en la biblioteca
quedan a false hasta su próximo refresco TMDB; su carpeta no se mueve.

Revision ID: 0009_obra_infantil
Revises: 0008_indexadores_genericos
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_obra_infantil"
down_revision: str | None = "0008_indexadores_genericos"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "obra",
        sa.Column("infantil", sa.Boolean(), nullable=False, server_default="false"),
        schema="catalogo",
    )


def downgrade() -> None:
    op.drop_column("obra", "infantil", schema="catalogo")
