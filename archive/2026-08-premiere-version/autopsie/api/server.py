"""API locale FastAPI : lecture de la base + validation des tags.

Consommée en V1 par le front React « Le Test des 30 » (GDD §9). SQLite ne
partage pas ses connexions entre threads (FastAPI exécute les endpoints
sync dans un threadpool) → une connexion COURTE par requête, ouverte sur
``db_path`` (une base fichier, pas ``:memory:``).
"""
from __future__ import annotations

import io
import sqlite3
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from .. import db
from ..config import Settings
from ..constants import ALL_TAGS, TARGET_CS_MIN, TARGET_KP, TARGET_MAX_DEATHS


class ValidatePayload(BaseModel):
    """Corps de POST /api/deaths/{id}/validate."""

    tag: str
    note: str | None = None


def create_app(db_path: Path | str, settings: Settings | None = None) -> FastAPI:
    """Construit l'application FastAPI branchée sur la base ``db_path``."""
    settings = settings or Settings()
    app = FastAPI(title="AUTOPSIE", version="0.1.0")

    def _connect() -> sqlite3.Connection:
        # Connexion par requête : sûre vis-à-vis du threadpool FastAPI.
        return db.connect(db_path)

    @app.get("/api/matches")
    def api_matches() -> list[dict]:
        conn = _connect()
        try:
            return [asdict(m) for m in db.list_matches(conn)]
        finally:
            conn.close()

    @app.get("/api/matches/{match_id}")
    def api_match(match_id: str) -> dict:
        conn = _connect()
        try:
            match = db.get_match(conn, match_id)
            if match is None:
                raise HTTPException(status_code=404, detail=f"partie inconnue : {match_id}")
            deaths = db.list_deaths(conn, match_id)
            return {"match": asdict(match), "deaths": [asdict(d) for d in deaths]}
        finally:
            conn.close()

    @app.get("/api/deaths")
    def api_deaths() -> list[dict]:
        conn = _connect()
        try:
            return [asdict(d) for d in db.list_deaths(conn)]
        finally:
            conn.close()

    @app.post("/api/deaths/{death_id}/validate")
    def api_validate(death_id: int, payload: ValidatePayload) -> dict:
        if payload.tag not in ALL_TAGS:
            raise HTTPException(status_code=422, detail=f"tag inconnu : {payload.tag!r}")
        conn = _connect()
        try:
            if db.get_death(conn, death_id) is None:
                raise HTTPException(status_code=404, detail=f"mort inconnue : {death_id}")
            db.validate_death(conn, death_id, payload.tag, payload.note)
            return asdict(db.get_death(conn, death_id))
        finally:
            conn.close()

    @app.get("/api/stats")
    def api_stats() -> dict:
        conn = _connect()
        try:
            return {
                "kpi": db.kpi_summary(conn),
                "tag_counts": db.tag_counts(conn),
                "targets": {
                    "max_deaths": TARGET_MAX_DEATHS,
                    "cs_min": TARGET_CS_MIN,
                    "kp": TARGET_KP,
                },
            }
        finally:
            conn.close()

    @app.get("/api/images/heatmap")
    def api_heatmap(last: int | None = None) -> StreamingResponse:
        # Import paresseux : M6 est optionnel du point de vue de l'API.
        try:
            from ..mapping import render as map_render
        except ImportError as exc:
            raise HTTPException(
                status_code=503, detail="module mapping indisponible"
            ) from exc
        conn = _connect()
        try:
            points = db.all_death_points(conn, last_n_matches=last)
        finally:
            conn.close()
        image = map_render.render_heatmap(points, settings.assets_dir)
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        buf.seek(0)
        return StreamingResponse(buf, media_type="image/png")

    return app
