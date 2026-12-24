"""PostGIS: spatial indexes on points and visits, and views with geography and route lines

Revision ID: a1c9e5f70b21
Revises: b019e0cbc2d4
Create Date: 2026-12-24

"""

from collections.abc import Sequence

from alembic import op

revision: str = "a1c9e5f70b21"
down_revision: str | Sequence[str] | None = "b019e0cbc2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Named with their schema: an app's connection searches only its own.
GEOG = "(public.ST_SetSRID(public.ST_MakePoint(lon, lat), 4326)::public.geography)"
LINE = "public.ST_MakeLine(public.ST_SetSRID(public.ST_MakePoint(lon, lat), 4326) ORDER BY at)"


def upgrade() -> None:
    """Nothing on SQLite. On Postgres the extension is created by its superuser beforehand (a no-op here then)."""
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis SCHEMA public")
    op.execute(f"CREATE INDEX ix_location_points_geog ON points USING gist ({GEOG})")
    op.execute(f"CREATE INDEX ix_location_visits_geog ON visits USING gist ({GEOG})")
    op.execute(f"CREATE VIEW positions AS SELECT points.*, {GEOG} AS geog FROM points")
    op.execute(f"CREATE VIEW stops AS SELECT visits.*, {GEOG} AS geog FROM visits")
    op.execute(
        "CREATE VIEW track_lines AS SELECT account, source, ext_id, min(at) AS start_at, max(at) AS end_at, "
        f"{LINE} AS line FROM points WHERE source IN ('garmin', 'strava') GROUP BY account, source, ext_id"
    )


def downgrade() -> None:
    """The extension stays: other schemas may use it."""
    if op.get_bind().dialect.name != "postgresql":
        return
    for view in ("track_lines", "stops", "positions"):
        op.execute(f"DROP VIEW {view}")
    op.execute("DROP INDEX ix_location_visits_geog")
    op.execute("DROP INDEX ix_location_points_geog")
