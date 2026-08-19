"""Géométrie heuristique de la Faille (M5, ARCHITECTURE.md §M5).

Zones attribuées par PRIORITÉ décroissante : BASE > RIVER > lane (TOP/MID/BOT)
> JUNGLE. Toutes les constantes viennent de ``constants.py`` ; les nexus sont
approximés par les coins de carte (0,0) et (15000,15000).
"""
from __future__ import annotations

import math

from ..constants import (
    BASE_RADIUS,
    BLUE_TEAM,
    LANE_EDGE_FAR,
    LANE_EDGE_WIDTH,
    MAP_MAX,
    MAP_MIN,
    MID_LANE_HALF_WIDTH,
    RED_TEAM,
    RIVER_CENTER,
    RIVER_HALF_WIDTH,
    TOWERS,
)
from ..models import BuildingEvent

# Nexus approximés par les coins de la carte (suffisant pour des marges ≥ 800 u)
_BLUE_NEXUS: tuple[float, float] = (MAP_MIN, MAP_MIN)
_RED_NEXUS: tuple[float, float] = (MAP_MAX, MAP_MAX)


def dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Distance euclidienne en unités de jeu."""
    return math.dist(a, b)


def zone_of(x: float, y: float) -> str:
    """Zone heuristique : "BASE" | "RIVER" | "TOP" | "MID" | "BOT" | "JUNGLE"."""
    if (dist((x, y), _BLUE_NEXUS) < BASE_RADIUS
            or dist((x, y), _RED_NEXUS) < BASE_RADIUS):
        return "BASE"
    if abs(x + y - RIVER_CENTER) <= RIVER_HALF_WIDTH:
        return "RIVER"
    if x < LANE_EDGE_WIDTH or y > LANE_EDGE_FAR:
        return "TOP"
    if y < LANE_EDGE_WIDTH or x > LANE_EDGE_FAR:
        return "BOT"
    if abs(x - y) < MID_LANE_HALF_WIDTH:
        return "MID"
    return "JUNGLE"


def is_enemy_territory(x: float, y: float, team: int) -> bool:
    """Moitié de carte adverse : au-delà de la rivière (anti-diagonale)."""
    if team == BLUE_TEAM:
        return x + y > RIVER_CENTER + RIVER_HALF_WIDTH   # > 15800
    return x + y < RIVER_CENTER - RIVER_HALF_WIDTH       # < 13800


def is_enemy_jungle(x: float, y: float, team: int) -> bool:
    """Jungle ennemie : zone JUNGLE ∧ territoire adverse."""
    return zone_of(x, y) == "JUNGLE" and is_enemy_territory(x, y, team)


def is_deep_enemy_lane(x: float, y: float, team: int, margin: float) -> bool:
    """Lane ennemie profonde : lane ∧ territoire adverse ∧ au-delà de la T2.

    Critère : dist(position, nexus ennemi) ≤ dist(T2 ennemie de la lane,
    nexus ennemi) + margin. La profondeur reste purement géométrique :
    l'état (détruite ou non) des tours n'entre pas en jeu ici.
    """
    zone = zone_of(x, y)
    if zone not in ("TOP", "MID", "BOT"):
        return False
    if not is_enemy_territory(x, y, team):
        return False
    enemy = RED_TEAM if team == BLUE_TEAM else BLUE_TEAM
    nexus = _RED_NEXUS if enemy == RED_TEAM else _BLUE_NEXUS
    t2 = next(t for t in TOWERS[enemy] if t[0] == zone and t[1] == 2)
    return dist((x, y), nexus) <= dist((t2[2], t2[3]), nexus) + margin


def standing_towers(
    team: int, building_events: list[BuildingEvent], ts_ms: int
) -> list[tuple[str, int, int, int]]:
    """Tours de ``team`` encore debout à l'instant ``ts_ms``.

    Chaque BUILDING_KILL de tour subi par ``team`` STRICTEMENT AVANT ts est
    associé à la tour debout la plus proche de sa position, qui est retirée.
    Les inhibiteurs et les événements sans position sont ignorés.
    """
    towers = list(TOWERS[team])
    for ev in sorted(building_events, key=lambda e: e.ts_ms):
        if ev.team_id != team or ev.ts_ms >= ts_ms:
            continue
        if ev.building_type is not None and ev.building_type != "TOWER_BUILDING":
            continue
        if ev.x is None or ev.y is None or not towers:
            continue
        nearest = min(towers, key=lambda t: dist((ev.x, ev.y), (t[2], t[3])))
        towers.remove(nearest)
    return towers


def dist_nearest_own_tower(
    x: float, y: float, team: int,
    building_events: list[BuildingEvent], ts_ms: int,
) -> float:
    """Distance à la tour alliée debout la plus proche (inf si aucune)."""
    towers = standing_towers(team, building_events, ts_ms)
    if not towers:
        return float("inf")
    return min(dist((x, y), (t[2], t[3])) for t in towers)
