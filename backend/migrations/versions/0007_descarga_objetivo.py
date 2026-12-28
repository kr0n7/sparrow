"""descargas.descarga.objetivo (pack de respaldo con descarga parcial)

Guarda qué episodios (TMDB) se buscan dentro de un pack de temporada cuando el
capítulo suelto no sale en los indexadores: solo se descargan e importan esos.

Revision ID: 0007_descarga_objetivo
Revises: 0006_perfil_identificado
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_descarga_objetivo"
down_revision: str | None = "0006_perfil_identificado"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("descarga", sa.Column("objetivo", postgresql.JSONB(), nullable=True),
                  schema="descargas")


def downgrade() -> None:
    op.drop_column("descarga", "objetivo", schema="descargas")
