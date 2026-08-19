"""Moteur de règles R1-R5 (GDD §6) : pré-tagging de la cause de chaque mort.

Chaque règle est indépendante et renvoie un ``TagProposal`` (ou None).
``tag_death`` travaille sur une ``Death`` DÉJÀ enrichie par l'ingestion
(``dist_closest_ally``, ``n_killers``) — il ne recalcule pas ces contextes.
Confiances fixes : R1 0.7, R2 0.75, R3 0.7, R4 0.8, R5 0.5 (plafonnée, GDD).
"""
from __future__ import annotations

import sqlite3

from .. import db
from ..config import Thresholds
from ..constants import (
    OBJECTIVE_PITS,
    TAG_DIVE,
    TAG_FACECHECK,
    TAG_FIGHT_SANS_ENJEU,
    TAG_OVERSTAY,
    TAG_PRE_OBJECTIF,
)
from ..models import Death, MatchSummary, TagProposal
from . import geometry
from .context import RuleContext, build_context
from .spawns import spawns_in_window


def _r1_fight_sans_enjeu(death: Death, ctx: RuleContext, th: Thresholds) -> TagProposal | None:
    """R1 — mort isolée, sans objectif imminent ni kill allié adjacent."""
    if death.dist_closest_ally is None or death.dist_closest_ally <= th.r1_ally_distance:
        return None
    t = death.game_ts_ms
    if spawns_in_window(ctx.spawns, t, t + int(th.r1_objective_window_s * 1000)):
        return None
    w = int(th.r1_ally_kill_window_s * 1000)
    for k in ctx.kill_events:
        if (k.killer_team == ctx.match.team_id
                and k.victim_participant_id != ctx.match.participant_id
                and t - w <= k.ts_ms <= t + w):
            return None
    return TagProposal(
        tag=TAG_FIGHT_SANS_ENJEU, confidence=0.7, rule="R1",
        details=(f"allié le + proche à {death.dist_closest_ally:.0f} u, "
                 f"aucun spawn sous {th.r1_objective_window_s:.0f} s, "
                 f"aucun kill allié à ±{th.r1_ally_kill_window_s:.0f} s"),
    )


def _r2_facecheck(death: Death, ctx: RuleContext, th: Thresholds) -> TagProposal | None:
    """R2 — mort en jungle ennemie sans ward alliée récente à proximité."""
    if not geometry.is_enemy_jungle(death.x, death.y, ctx.match.team_id):
        return None
    t = death.game_ts_ms
    w = int(th.r2_ward_window_s * 1000)
    for ward in ctx.ward_events:
        if ward.event_type != "PLACED" or ward.team_id != ctx.match.team_id:
            continue
        if ward.x is None or ward.y is None:   # ward sans position → ignorée
            continue
        if (t - w <= ward.ts_ms <= t
                and geometry.dist((death.x, death.y), (ward.x, ward.y)) < th.r2_ward_distance):
            return None
    return TagProposal(
        tag=TAG_FACECHECK, confidence=0.75, rule="R2",
        details=(f"jungle ennemie, aucune ward alliée à < {th.r2_ward_distance:.0f} u "
                 f"dans les {th.r2_ward_window_s:.0f} s précédentes"),
    )


def _r3_pre_objectif(death: Death, ctx: RuleContext, th: Thresholds) -> TagProposal | None:
    """R3 — spawn imminent alors que le joueur meurt loin de la fosse."""
    t = death.game_ts_ms
    window = spawns_in_window(ctx.spawns, t, t + int(th.r3_spawn_window_s * 1000))
    for ts, kind in window:
        pit = OBJECTIVE_PITS.get(kind)
        if pit is None:
            continue
        d = geometry.dist((death.x, death.y), pit)
        if d > th.r3_objective_distance:
            return TagProposal(
                tag=TAG_PRE_OBJECTIF, confidence=0.7, rule="R3",
                details=(f"spawn {kind} à t+{(ts - t) / 1000:.0f} s, "
                         f"fosse à {d:.0f} u (> {th.r3_objective_distance:.0f})"),
            )
    return None


def _r4_dive(death: Death, ctx: RuleContext, th: Thresholds) -> TagProposal | None:
    """R4 — mort sous sa propre tour (debout à t) avec ≥ 2 ennemis crédités."""
    if death.n_killers < th.r4_min_killers:
        return None
    d = geometry.dist_nearest_own_tower(
        death.x, death.y, ctx.match.team_id, ctx.building_events, death.game_ts_ms)
    if d >= th.r4_tower_distance:
        return None
    return TagProposal(
        tag=TAG_DIVE, confidence=0.8, rule="R4",
        details=f"tour alliée debout à {d:.0f} u, {death.n_killers} tueurs crédités",
    )


def _r5_overstay(death: Death, ctx: RuleContext, th: Thresholds) -> TagProposal | None:
    """R5 — mort en lane ennemie profonde, isolé, hors fenêtre d'objectif."""
    if not geometry.is_deep_enemy_lane(
            death.x, death.y, ctx.match.team_id, th.r5_lane_depth_margin):
        return None
    if death.dist_closest_ally is None or death.dist_closest_ally <= th.r5_ally_distance:
        return None
    t = death.game_ts_ms
    if spawns_in_window(ctx.spawns, t, t + int(th.r5_objective_window_s * 1000)):
        return None
    return TagProposal(
        tag=TAG_OVERSTAY, confidence=0.5, rule="R5",   # plafonnée à moyenne (GDD)
        details=(f"lane ennemie profonde, allié le + proche à "
                 f"{death.dist_closest_ally:.0f} u, hors fenêtre d'objectif"),
    )


_RULES = (
    _r1_fight_sans_enjeu,
    _r2_facecheck,
    _r3_pre_objectif,
    _r4_dive,
    _r5_overstay,
)


def tag_death(death: Death, ctx: RuleContext, th: Thresholds) -> list[TagProposal]:
    """Applique R1-R5 (indépendantes) et trie les tags par confiance desc."""
    tags = [tag for rule in _RULES if (tag := rule(death, ctx, th)) is not None]
    tags.sort(key=lambda tag: -tag.confidence)   # tri stable : R1 avant R3 à 0.7
    return tags


def tag_all_deaths(conn: sqlite3.Connection, match: MatchSummary, th: Thresholds) -> int:
    """Taggue toutes les morts de la partie et écrit en base. → nb de morts."""
    ctx = build_context(conn, match)
    deaths = db.list_deaths(conn, match.match_id)
    for death in deaths:
        db.update_death_tags(conn, death.id, tag_death(death, ctx, th))
    return len(deaths)
