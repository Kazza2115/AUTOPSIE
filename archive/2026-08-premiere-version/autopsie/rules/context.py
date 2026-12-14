"""Contexte de règles : tout ce qu'il faut pour tagger les morts d'une partie.

``build_context`` lit la base via ``db.*_for`` — le moteur (engine.py) reste
pur ensuite : il ne touche jamais SQLite pour évaluer une règle.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from .. import db
from ..models import BuildingEvent, KillEvent, MatchSummary, ObjectiveEvent, WardEvent
from .spawns import derive_spawns


@dataclass
class RuleContext:
    """Instantané des données d'une partie côté règles (GDD §6)."""

    match: MatchSummary
    spawns: list[tuple[int, str]]
    kill_events: list[KillEvent]
    ward_events: list[WardEvent]
    building_events: list[BuildingEvent]


def build_context(conn: sqlite3.Connection, match: MatchSummary) -> RuleContext:
    """Charge événements + calendrier des spawns depuis la base."""
    objectives: list[ObjectiveEvent] = db.objective_events_for(conn, match.match_id)
    return RuleContext(
        match=match,
        spawns=derive_spawns(objectives, match.duration_s),
        kill_events=db.kill_events_for(conn, match.match_id),
        ward_events=db.ward_events_for(conn, match.match_id),
        building_events=db.building_events_for(conn, match.match_id),
    )
