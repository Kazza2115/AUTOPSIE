"""Tests ciblés de rules/geometry.py (cas du contrat ARCHITECTURE.md §M5)."""
from __future__ import annotations

import math

import pytest

from autopsie.constants import BLUE_TEAM, RED_TEAM, TOWERS
from autopsie.models import BuildingEvent
from autopsie.rules import geometry


def test_dist_euclidienne():
    assert geometry.dist((0, 0), (3, 4)) == pytest.approx(5.0)


def test_zone_of_cas_contractuels():
    # Priorité base > rivière > lane > jungle
    assert geometry.zone_of(10300, 1100) == "BOT"      # couloir bot (y < 1800)
    assert geometry.zone_of(11100, 6900) == "JUNGLE"   # jungle rouge côté bot
    assert geometry.zone_of(7400, 7600) == "RIVER"     # x + y = 15000
    assert geometry.zone_of(2000, 12000) == "RIVER"    # x + y = 14000 (rivière top)
    assert geometry.zone_of(500, 500) == "BASE"        # fontaine bleue


def test_zone_of_complements():
    assert geometry.zone_of(14500, 14600) == "BASE"    # base rouge
    assert geometry.zone_of(900, 9000) == "TOP"        # couloir top (x < 1800)
    assert geometry.zone_of(6200, 6200) == "MID"       # diagonale, hors rivière
    assert geometry.zone_of(4600, 7800) == "JUNGLE"    # jungle bleue côté top


def test_is_enemy_territory():
    # Bleu : au-delà de la rivière (x + y > 15800) ; rouge : symétrique.
    assert geometry.is_enemy_territory(11100, 6900, BLUE_TEAM)
    assert not geometry.is_enemy_territory(7400, 7600, BLUE_TEAM)
    assert geometry.is_enemy_territory(4600, 7800, RED_TEAM)
    assert not geometry.is_enemy_territory(11100, 6900, RED_TEAM)


def test_is_enemy_jungle():
    assert geometry.is_enemy_jungle(11100, 6900, BLUE_TEAM)
    assert not geometry.is_enemy_jungle(11100, 6900, RED_TEAM)   # sa propre jungle
    assert not geometry.is_enemy_jungle(7400, 7600, BLUE_TEAM)   # rivière, pas jungle


def test_is_deep_enemy_lane():
    # Bot rouge, au-delà de la T2 (13327, 8226) + marge 800 → profond
    assert geometry.is_deep_enemy_lane(13500, 8600, BLUE_TEAM, 800)
    # Mid côté rouge mais en amont de la T2 (9767, 10113) → pas profond
    assert not geometry.is_deep_enemy_lane(9000, 9200, BLUE_TEAM, 800)
    # Jungle ennemie : pas une lane → jamais "deep lane"
    assert not geometry.is_deep_enemy_lane(11100, 6900, BLUE_TEAM, 800)
    # Territoire allié → non
    assert not geometry.is_deep_enemy_lane(10300, 1100, BLUE_TEAM, 800)


def _bot_t1_kill(ts_ms: int, team: int = BLUE_TEAM) -> BuildingEvent:
    """BUILDING_KILL sur la T1 bot bleue (position exacte de la tour)."""
    return BuildingEvent(match_id="M", ts_ms=ts_ms, team_id=team,
                         lane="BOT_LANE", building_type="TOWER_BUILDING",
                         tower_type="OUTER_TURRET", x=10504, y=1029)


def test_standing_towers_exclut_les_tours_detruites_avant_ts():
    ev = _bot_t1_kill(960000)
    assert len(geometry.standing_towers(BLUE_TEAM, [], 900000)) == 11
    # Avant la destruction (et à l'instant exact) : la tour compte encore
    assert len(geometry.standing_towers(BLUE_TEAM, [ev], 900000)) == 11
    assert len(geometry.standing_towers(BLUE_TEAM, [ev], 960000)) == 11
    # Après : la T1 bot est retirée (associée par plus proche position)
    after = geometry.standing_towers(BLUE_TEAM, [ev], 1000000)
    assert len(after) == 10
    assert ("BOT", 1, 10504, 1029) not in after
    # Un bâtiment de l'équipe adverse ne touche pas aux tours bleues
    red_ev = BuildingEvent(match_id="M", ts_ms=100000, team_id=RED_TEAM,
                           lane="BOT_LANE", building_type="TOWER_BUILDING",
                           tower_type="OUTER_TURRET", x=13866, y=4505)
    assert len(geometry.standing_towers(BLUE_TEAM, [red_ev], 1000000)) == 11
    # Un inhibiteur détruit ne retire aucune tour
    inhib = BuildingEvent(match_id="M", ts_ms=100000, team_id=BLUE_TEAM,
                          lane="BOT_LANE", building_type="INHIBITOR_BUILDING",
                          tower_type=None, x=3452, y=1236)
    assert len(geometry.standing_towers(BLUE_TEAM, [inhib], 1000000)) == 11


def test_dist_nearest_own_tower_avant_apres_destruction():
    ev = _bot_t1_kill(960000)
    x, y = 10300, 1100
    d_t1 = math.dist((x, y), (10504, 1029))   # T1 bot bleue
    d_t2 = math.dist((x, y), (6919, 1483))    # T2 bot bleue (plus proche suivante)
    # Mort AVANT la destruction : la T1 compte encore
    assert geometry.dist_nearest_own_tower(x, y, BLUE_TEAM, [ev], 900000) == pytest.approx(d_t1)
    # Mort APRÈS : la T1 ne compte plus → distance à la T2
    assert geometry.dist_nearest_own_tower(x, y, BLUE_TEAM, [ev], 1000000) == pytest.approx(d_t2)


def test_dist_nearest_own_tower_plus_aucune_tour():
    # Toutes les tours bleues rasées avant ts → inf
    evs = [BuildingEvent(match_id="M", ts_ms=i, team_id=BLUE_TEAM,
                         lane=None, building_type="TOWER_BUILDING",
                         tower_type=None, x=tx, y=ty)
           for i, (_, _, tx, ty) in enumerate(TOWERS[BLUE_TEAM])]
    assert geometry.dist_nearest_own_tower(7500, 7500, BLUE_TEAM, evs, 999999) == float("inf")
