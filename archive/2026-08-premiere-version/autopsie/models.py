"""Modèles de données partagés (GDD §8).

Des dataclasses simples, sérialisables vers/depuis SQLite (db.py) et JSON.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field


@dataclass
class TagProposal:
    """Un tag candidat produit par le moteur de règles, avec sa confiance."""

    tag: str
    confidence: float          # 0.0 - 1.0
    rule: str                  # "R1".."R5" (ou "M7" plus tard)
    details: str = ""          # justification courte, affichée dans l'UI

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "TagProposal":
        return cls(**d)


def tags_to_json(tags: list[TagProposal]) -> str:
    return json.dumps([t.to_dict() for t in tags], ensure_ascii=False)


def tags_from_json(raw: str | None) -> list[TagProposal]:
    if not raw:
        return []
    return [TagProposal.from_dict(d) for d in json.loads(raw)]


@dataclass
class MatchSummary:
    """Ligne de la table ``matches`` : le scoreboard du joueur."""

    match_id: str
    game_creation_ms: int
    patch: str
    champion: str
    win: bool
    duration_s: int
    kills: int
    deaths: int
    assists: int
    cs: int
    cs_min: float
    kp: float                  # kill participation 0.0 - 1.0
    dmg_share: float           # part des dégâts champions de l'équipe
    vision_score: int
    gold: int
    role: str
    team_id: int
    participant_id: int
    offset_sync: float | None = None   # M3 (V1)
    vod_path: str | None = None        # M2 (V1)


@dataclass
class Death:
    """Une mort du joueur, enrichie de son contexte chiffré."""

    match_id: str
    death_index: int           # n-ième mort de la partie (1-based)
    game_ts_ms: int
    x: int
    y: int
    killer_champion: str | None
    assist_champions: list[str] = field(default_factory=list)
    n_killers: int = 1         # killer + assists
    gold_diff_at_minute: int | None = None   # or d'équipe, >0 = équipe devant
    dist_closest_ally: float | None = None   # frame de la minute concernée
    closest_ally_champion: str | None = None
    damage_summary: dict | None = None       # victimDamageReceived agrégé
    tags_proposed: list[TagProposal] = field(default_factory=list)
    tag_validated: str | None = None
    note: str | None = None
    clip_path: str | None = None       # M4 (V1)
    verdict_ia: str | None = None      # M7 (V1.5)
    id: int | None = None              # rowid SQLite


@dataclass
class PlayerFrame:
    """Frame minute du joueur (table ``frames_perso``)."""

    match_id: str
    minute: int
    x: int
    y: int
    current_gold: int
    total_gold: int
    cs: int
    xp: int
    team_gold_diff: int        # or total équipe - or total équipe adverse


@dataclass
class KillEvent:
    """Tout CHAMPION_KILL de la partie (pour la règle R1 : kills alliés)."""

    match_id: str
    ts_ms: int
    killer_participant_id: int   # 0 = exécution (tour, sbires)
    victim_participant_id: int
    killer_team: int | None      # None si exécution
    x: int
    y: int


@dataclass
class ObjectiveEvent:
    """ELITE_MONSTER_KILL de la timeline."""

    match_id: str
    ts_ms: int
    monster_type: str          # DRAGON / BARON_NASHOR / RIFTHERALD
    monster_sub_type: str | None
    killer_team: int | None
    x: int | None = None
    y: int | None = None


@dataclass
class WardEvent:
    """WARD_PLACED / WARD_KILL.

    La timeline ne fournit PAS la position des wards : x/y sont approchés
    par la position du poseur à la frame la plus proche (limitation assumée,
    documentée dans ARCHITECTURE.md).
    """

    match_id: str
    ts_ms: int
    event_type: str            # "PLACED" | "KILLED"
    ward_type: str | None
    creator_participant_id: int | None
    team_id: int | None        # équipe du poseur
    x: int | None = None
    y: int | None = None


@dataclass
class BuildingEvent:
    """BUILDING_KILL — sert à savoir quelles tours sont debout à un instant t."""

    match_id: str
    ts_ms: int
    team_id: int               # équipe PROPRIÉTAIRE du bâtiment détruit
    lane: str | None           # TOP_LANE / MID_LANE / BOT_LANE
    building_type: str | None  # TOWER_BUILDING / INHIBITOR_BUILDING
    tower_type: str | None     # OUTER_TURRET / INNER_TURRET / BASE_TURRET / NEXUS_TURRET
    x: int | None = None
    y: int | None = None
