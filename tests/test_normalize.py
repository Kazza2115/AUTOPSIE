"""Tests M1 — normalisation pure des DTO (factories synthétiques, zéro réseau)."""
from __future__ import annotations

import importlib
import math
import sys

import pytest

from autopsie.config import Settings
from autopsie.ingest.normalize import (
    extract_building_events,
    extract_deaths,
    extract_kill_events,
    extract_objective_events,
    extract_player_frames,
    extract_ward_events,
    normalize_match,
)
from tests.factories import (
    DEMO_MATCH_ID,
    PLAYER_PUUID,
    _gold,
    demo_game,
    make_champion_kill,
    make_frame,
    make_match_dto,
    make_participant_frame,
    make_timeline_dto,
)


@pytest.fixture(scope="module")
def demo() -> tuple[dict, dict]:
    return demo_game()


def _expected_team_gold_diff(minute: int) -> int:
    """Recalcule Σ or bleu − Σ or rouge depuis la formule _gold des factories."""
    blue = sum(_gold(minute, pid) for pid in range(1, 6))
    red = sum(_gold(minute, pid) for pid in range(6, 11))
    return blue - red


# ---------------------------------------------------------------------------
# normalize_match
# ---------------------------------------------------------------------------

def test_normalize_match_summary(demo):
    match_dto, _ = demo
    m = normalize_match(match_dto, PLAYER_PUUID)

    assert m.match_id == DEMO_MATCH_ID
    assert m.game_creation_ms == 1755600000000
    assert (m.kills, m.deaths, m.assists) == (7, 6, 8)
    assert m.cs == 210                       # 190 sbires + 20 neutres
    assert m.cs_min == pytest.approx(7.0)    # 210 CS en 30 min
    assert m.kp == pytest.approx(0.6)        # (7+8) / 25 kills d'équipe
    assert m.dmg_share == pytest.approx(22000 / 78000)
    assert m.patch == "16.16"
    assert m.champion == "Vayne"
    assert m.win is True
    assert m.duration_s == 1800
    assert m.role == "BOTTOM"
    assert m.team_id == 100
    assert m.participant_id == 4
    assert m.gold == 13500
    assert m.vision_score == 32


def test_normalize_match_unknown_puuid(demo):
    match_dto, _ = demo
    with pytest.raises(ValueError):
        normalize_match(match_dto, "PUUID-INCONNU")


def test_game_duration_in_milliseconds():
    # Vieux matchs (< 11.20) : gameDuration en millisecondes.
    match_dto = make_match_dto(duration_s=1_800_000)
    m = normalize_match(match_dto, PLAYER_PUUID)
    assert m.duration_s == 1800
    assert m.cs_min == pytest.approx((160 + 10) / 30)


# ---------------------------------------------------------------------------
# extract_deaths — les 6 morts du joueur et leur contexte
# ---------------------------------------------------------------------------

def test_deaths_chronological_order(demo):
    match_dto, timeline_dto = demo
    deaths = extract_deaths(timeline_dto, match_dto, PLAYER_PUUID)

    assert len(deaths) == 6
    assert [d.death_index for d in deaths] == [1, 2, 3, 4, 5, 6]
    assert [d.game_ts_ms for d in deaths] == [
        360000, 870000, 900000, 1260000, 1500000, 1680000]
    assert all(d.match_id == DEMO_MATCH_ID for d in deaths)


def test_death_1_dive_context(demo):
    match_dto, timeline_dto = demo
    d1 = extract_deaths(timeline_dto, match_dto, PLAYER_PUUID)[0]

    assert (d1.x, d1.y) == (10300, 1100)
    assert d1.killer_champion == "Jinx"
    assert d1.assist_champions == ["Leona"]
    assert d1.n_killers == 2
    # Frame minute 6 : Thresh (pid 5) en (10600, 900) → hypot(300, 200) ≈ 361
    assert d1.dist_closest_ally == pytest.approx(math.hypot(300, 200))
    assert d1.dist_closest_ally == pytest.approx(361, abs=1)
    assert d1.closest_ally_champion == "Thresh"
    assert d1.gold_diff_at_minute == _expected_team_gold_diff(6)


def test_death_1_damage_summary(demo):
    match_dto, timeline_dto = demo
    ds = extract_deaths(timeline_dto, match_dto, PLAYER_PUUID)[0].damage_summary

    assert ds["total"] == 1270
    assert ds["physical"] == 820
    assert ds["magic"] == 450
    assert ds["true"] == 0
    assert len(ds["par_source"]) == 2
    # Sources triées par dégâts décroissants
    assert ds["par_source"][0] == {"name": "Jinx", "total": 820}
    assert ds["par_source"][1] == {"name": "Leona", "total": 450}


def test_death_5_overstay_n_killers(demo):
    # D4 du GDD = 5e mort chronologique (25:00) : Syndra + Jinx → 2 tueurs.
    match_dto, timeline_dto = demo
    d = extract_deaths(timeline_dto, match_dto, PLAYER_PUUID)[4]

    assert d.game_ts_ms == 1500000
    assert d.killer_champion == "Syndra"
    assert d.assist_champions == ["Jinx"]
    assert d.n_killers == 2
    assert d.damage_summary["total"] == 2000


def test_deaths_gold_diff_from_closest_frame(demo):
    match_dto, timeline_dto = demo
    for d in extract_deaths(timeline_dto, match_dto, PLAYER_PUUID):
        minute = (d.game_ts_ms + 30000) // 60000
        assert d.gold_diff_at_minute == _expected_team_gold_diff(minute)


def test_death_killer_zero_execution():
    # killerId = 0 : exécution (tour/sbires) → pas de tueur crédité.
    match_dto = make_match_dto()
    ev = make_champion_kill(65000, 4, 0, x=1000, y=1000)
    frames = [
        make_frame(0, {pid: make_participant_frame(pid, 500, 500)
                       for pid in range(1, 11)}),
        make_frame(60000, {pid: make_participant_frame(pid, 1000 + pid, 1000)
                           for pid in range(1, 11)}, [ev]),
    ]
    timeline_dto = make_timeline_dto(frames)

    deaths = extract_deaths(timeline_dto, match_dto, PLAYER_PUUID)
    assert len(deaths) == 1
    assert deaths[0].killer_champion is None
    assert deaths[0].n_killers == 0          # len(assists), pas 1 + len

    kills = extract_kill_events(timeline_dto, match_dto)
    assert kills[0].killer_participant_id == 0
    assert kills[0].killer_team is None


# ---------------------------------------------------------------------------
# extract_player_frames — 31 frames, team_gold_diff cohérent
# ---------------------------------------------------------------------------

def test_player_frames(demo):
    match_dto, timeline_dto = demo
    frames = extract_player_frames(timeline_dto, match_dto, PLAYER_PUUID)

    assert len(frames) == 31
    assert [f.minute for f in frames] == list(range(31))
    for f in frames:
        assert f.match_id == DEMO_MATCH_ID
        assert f.total_gold == _gold(f.minute, 4)
        assert f.cs == f.minute * 7          # ADC : minionsKilled = 7/min
        assert f.team_gold_diff == _expected_team_gold_diff(f.minute)
    # Ancrage en dur de la formule : 5 × 15 × minute − 175
    assert frames[6].team_gold_diff == 275
    assert frames[30].team_gold_diff == 2075
    # Position du joueur à la minute 15 (override D2 : jungle ennemie)
    f15 = frames[15]
    assert (f15.x, f15.y) == (11100, 6900)


# ---------------------------------------------------------------------------
# extract_kill_events / extract_objective_events
# ---------------------------------------------------------------------------

def test_kill_events(demo):
    match_dto, timeline_dto = demo
    kills = extract_kill_events(timeline_dto, match_dto)

    assert len(kills) == 11                  # 6 morts du joueur + 5 autres kills
    assert [k.ts_ms for k in kills] == sorted(k.ts_ms for k in kills)
    # Kill allié à 9:00 : le joueur (pid 4, équipe bleue) tue Jinx (pid 9)
    k = next(k for k in kills if k.ts_ms == 540000)
    assert k.killer_participant_id == 4
    assert k.victim_participant_id == 9
    assert k.killer_team == 100
    assert (k.x, k.y) == (10800, 1200)


def test_objective_events(demo):
    match_dto, timeline_dto = demo
    objs = extract_objective_events(timeline_dto, match_dto)

    assert [(o.ts_ms, o.monster_type) for o in objs] == [
        (570000, "RIFTHERALD"),
        (600000, "DRAGON"),
        (930000, "DRAGON"),
        (1380000, "DRAGON"),
    ]
    assert all(o.killer_team == 200 for o in objs)   # tués par Lee Sin (pid 7)
    assert objs[0].monster_sub_type is None
    assert objs[1].monster_sub_type == "FIRE_DRAGON"
    assert (objs[0].x, objs[0].y) == (4952, 10387)   # fosse Baron/Héraut
    assert (objs[1].x, objs[1].y) == (9866, 4414)    # fosse dragon


# ---------------------------------------------------------------------------
# extract_ward_events — positions approchées par la frame du POSEUR
# ---------------------------------------------------------------------------

def test_ward_events(demo):
    match_dto, timeline_dto = demo
    wards = extract_ward_events(timeline_dto, match_dto)
    placed = [w for w in wards if w.event_type == "PLACED"]
    killed = [w for w in wards if w.event_type == "KILLED"]

    assert len(placed) == 5
    assert len(killed) == 1

    # Ward 14:20 de Thresh (pid 5) → frame la plus proche = minute 14,
    # où le support est en base (600, 600) : c'est l'approximation voulue.
    w860 = next(w for w in placed if w.ts_ms == 860000)
    assert w860.creator_participant_id == 5
    assert w860.team_id == 100
    assert (w860.x, w860.y) == (600, 600)

    # Ward 2:30 de Thresh → frame minute 3, position de lane bot
    w150 = next(w for w in placed if w.ts_ms == 150000)
    assert (w150.x, w150.y) == (10600, 1300)
    # Ward ennemi (Leona, pid 10) → équipe rouge
    w200 = next(w for w in placed if w.ts_ms == 200000)
    assert w200.team_id == 200

    # WARD_KILL : équipe du tueur (Lee Sin), position inconnue → ignorée par R2
    wk = killed[0]
    assert wk.ts_ms == 700000
    assert wk.team_id == 200
    assert wk.x is None and wk.y is None


# ---------------------------------------------------------------------------
# extract_building_events
# ---------------------------------------------------------------------------

def test_building_events(demo):
    match_dto, timeline_dto = demo
    buildings = extract_building_events(timeline_dto, match_dto)

    assert len(buildings) == 2
    b1, b2 = buildings
    assert (b1.ts_ms, b1.team_id) == (960000, 100)   # tour bot bleue détruite
    assert (b2.ts_ms, b2.team_id) == (1020000, 200)  # tour bot rouge détruite
    assert b1.lane == "BOT_LANE"
    assert b1.building_type == "TOWER_BUILDING"
    assert b1.tower_type == "OUTER_TURRET"
    assert (b2.x, b2.y) == (13866, 4505)


# ---------------------------------------------------------------------------
# riot.py — instanciation seulement, import paresseux vérifié
# ---------------------------------------------------------------------------

def test_riot_ingestor_instantiation_is_offline():
    sys.modules.pop("riotwatcher", None)
    import autopsie.ingest.riot as riot_mod
    importlib.reload(riot_mod)
    assert "riotwatcher" not in sys.modules   # import paresseux : rien au niveau module

    ingestor = riot_mod.RiotIngestor(Settings())
    assert ingestor.settings.queue_id == 420
    assert "riotwatcher" not in sys.modules   # toujours rien après instanciation


def test_frame_finale_partielle_ne_duplique_pas_la_minute():
    """Régression : la timeline réelle finit par une frame PARTIELLE hors
    grille 60 s ; deux frames peuvent arrondir à la même minute → une seule
    doit survivre (la plus récente), sinon UNIQUE(match_id, minute) casse."""
    import copy

    from autopsie import db as db_mod
    from tests.factories import PLAYER_PUUID, demo_game

    match_dto, timeline_dto = demo_game()
    last = timeline_dto["info"]["frames"][-1]              # minute 30 (1 800 000)
    partial = copy.deepcopy(last)
    partial["timestamp"] = 1817000                         # fin à 30:17 → round → 30
    partial["participantFrames"]["4"]["position"] = {"x": 1234, "y": 4321}
    partial["events"] = []
    timeline_dto["info"]["frames"].append(partial)

    frames = extract_player_frames(timeline_dto, match_dto, PLAYER_PUUID)
    minutes = [f.minute for f in frames]
    assert len(minutes) == len(set(minutes)) == 31         # aucun doublon
    final = next(f for f in frames if f.minute == 30)
    assert (final.x, final.y) == (1234, 4321)              # la plus récente gagne

    conn = db_mod.connect(":memory:")                       # et la base l'accepte
    db_mod.upsert_match(conn, normalize_match(match_dto, PLAYER_PUUID))
    db_mod.replace_frames(conn, "EUW1_4242", frames)
