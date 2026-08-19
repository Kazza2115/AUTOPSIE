"""Orchestration d'une partie : DTO → base → tags → images (ARCHITECTURE.md).

``process_match`` est appelable hors-ligne avec des DTO venus de fichiers
(tests, démo). Idempotent : la ré-ingestion passe par ``db.replace_*`` et
``db.replace_deaths`` préserve les validations humaines par index de mort.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from . import db
from .config import Settings
from .ingest import normalize
from .mapping import render
from .models import MatchSummary
from .rules import engine

MATCH_MAP_NAME = "carte.png"


def _player_puuid(match_dto: dict, settings: Settings,
                  puuid: str | None = None) -> str:
    """PUUID du joueur : explicite si fourni (fiable même après un rename),
    sinon retrouvé par son Riot ID dans le DTO (insensible à la casse)."""
    if puuid:
        if puuid in match_dto["metadata"]["participants"]:
            return puuid
        raise ValueError(
            f"PUUID {puuid} absent de la partie "
            f"{match_dto['metadata']['matchId']}"
        )
    for p in match_dto["info"]["participants"]:
        if (p.get("riotIdGameName", "").casefold() == settings.game_name.casefold()
                and p.get("riotIdTagline", "").casefold() == settings.tag_line.casefold()):
            return p["puuid"]
    raise ValueError(
        f"joueur {settings.riot_id} introuvable dans la partie "
        f"{match_dto['metadata']['matchId']}"
    )


def render_match_images(conn: sqlite3.Connection, settings: Settings,
                        match_id: str) -> Path:
    """Carte de la partie + une carte par mort dans ``out/<match_id>/``.

    Appelé à l'ingestion, et par ``report`` quand les images manquent."""
    match_dir = Path(settings.out_dir) / match_id
    match_dir.mkdir(parents=True, exist_ok=True)
    deaths = db.list_deaths(conn, match_id)
    render.render_match_map(deaths, settings.assets_dir).save(
        match_dir / MATCH_MAP_NAME)
    for death in deaths:
        render.render_death_map(death, settings.assets_dir).save(
            match_dir / f"mort_{death.death_index}.png")
    return match_dir


def process_match(conn: sqlite3.Connection, settings: Settings,
                  match_dto: dict, timeline_dto: dict,
                  puuid: str | None = None) -> MatchSummary:
    """normalize → écritures base → tag des morts → images. → MatchSummary.

    Idempotent : ré-ingérer la même partie remplace les données dérivées
    mais conserve ``tag_validated`` / ``note`` (via ``db.replace_deaths``).
    ``puuid`` : identifie le joueur directement (sinon Riot ID de la config).
    """
    puuid = _player_puuid(match_dto, settings, puuid)

    # 1. Normalisation (fonctions pures M1)
    match = normalize.normalize_match(match_dto, puuid)
    frames = normalize.extract_player_frames(timeline_dto, match_dto, puuid)
    deaths = normalize.extract_deaths(timeline_dto, match_dto, puuid)
    kills = normalize.extract_kill_events(timeline_dto, match_dto)
    objectives = normalize.extract_objective_events(timeline_dto, match_dto)
    wards = normalize.extract_ward_events(timeline_dto, match_dto)
    buildings = normalize.extract_building_events(timeline_dto, match_dto)

    # 2. Écritures en base (remplacement idempotent par partie)
    db.upsert_match(conn, match)
    db.replace_deaths(conn, match.match_id, deaths)
    db.replace_frames(conn, match.match_id, frames)
    db.replace_kill_events(conn, match.match_id, kills)
    db.replace_objective_events(conn, match.match_id, objectives)
    db.replace_ward_events(conn, match.match_id, wards)
    db.replace_building_events(conn, match.match_id, buildings)

    # 3. Moteur de règles (M5) — écrit tags_proposed en base
    engine.tag_all_deaths(conn, match, settings.thresholds)

    # 4. Images (M6) : carte de la partie + une carte par mort
    render_match_images(conn, settings, match.match_id)
    return match


def refresh_tags(conn: sqlite3.Connection, settings: Settings) -> int:
    """Ré-applique les règles sur TOUTES les parties (après recalibrage).

    → nombre total de morts re-taggées.
    """
    total = 0
    for match in db.list_matches(conn):
        total += engine.tag_all_deaths(conn, match, settings.thresholds)
    return total
