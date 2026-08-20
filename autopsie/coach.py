"""Le coach : analyses poussées et constats actionnables, depuis la data seule.

Chaque analyse produit des chiffres (affichés dans le tableau de bord) et,
quand un seuil est franchi, un ``Insight`` : un constat priorisé, en français,
avec la preuve chiffrée et un conseil concret. Coach déterministe à base de
règles — le verdict IA par mort reste le périmètre du module M7 (V1.5).
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from . import db
from .config import Thresholds
from .constants import TARGET_CS_MIN, TARGET_MAX_DEATHS
from .models import Death, MatchSummary, PlayerFrame, WardEvent
from .rules import geometry

EARLY_END_MIN = 14      # fin de la phase de lane
MID_END_MIN = 25        # fin du mid-game

_ZONE_FR = {"BASE": "la base", "RIVER": "la rivière", "TOP": "la lane top",
            "MID": "la lane mid", "BOT": "la lane bot", "JUNGLE": "la jungle"}


@dataclass
class Insight:
    """Un constat du coach, priorisé (1.0 = critique) et justifié."""

    priority: float
    title: str
    message: str            # le conseil, actionnable
    evidence: str           # la preuve chiffrée
    category: str           # "lane" | "farm" | "position" | "vision" | "mental" | "pattern"


@dataclass
class CoachReport:
    """Toutes les analyses agrégées + les constats retenus."""

    n_matches: int = 0
    n_deaths: int = 0
    deaths_by_phase: dict[str, int] = field(default_factory=dict)   # early/mid/late
    cs_slices: list[tuple[str, float]] = field(default_factory=list)  # ("0-5", 7.2)
    first_death_avg_min: float | None = None
    first_death_win_min: float | None = None
    first_death_loss_min: float | None = None
    isolated_share: float | None = None       # part des morts à > seuil R1 d'un allié
    ahead_share: float | None = None          # part des morts équipe DEVANT
    behind_share: float | None = None
    wards_per_min: float | None = None
    longest_ward_gap_min: float | None = None
    damage_physical_share: float | None = None
    damage_magic_share: float | None = None
    top_killer: tuple[str, int] | None = None  # (champion, nb de morts)
    deadliest_zone: tuple[str, int] | None = None
    insights: list[Insight] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Analyses élémentaires (fonctions pures, testables)
# ---------------------------------------------------------------------------

def phase_of(ts_ms: int) -> str:
    minute = ts_ms / 60000
    if minute < EARLY_END_MIN:
        return "early"
    return "mid" if minute < MID_END_MIN else "late"


def deaths_by_phase(deaths: list[Death]) -> dict[str, int]:
    out = {"early": 0, "mid": 0, "late": 0}
    for d in deaths:
        out[phase_of(d.game_ts_ms)] += 1
    return out


def cs_per_slice(frames_by_match: list[list[PlayerFrame]],
                 slice_min: int = 5) -> list[tuple[str, float]]:
    """CS/min moyen par tranche de ``slice_min`` minutes, toutes parties."""
    sums: dict[int, list[float]] = {}
    for frames in frames_by_match:
        cs = {f.minute: f.cs for f in frames}
        last = max(cs) if cs else 0
        for start in range(0, last, slice_min):
            end = min(start + slice_min, last)
            if end - start < slice_min:      # tranche incomplète : ignorée
                continue
            if start in cs and end in cs:
                sums.setdefault(start, []).append((cs[end] - cs[start]) / slice_min)
    return [(f"{s}-{s + slice_min}", sum(v) / len(v))
            for s, v in sorted(sums.items())]


def first_death_minutes(deaths_by_match: dict[str, list[Death]]) -> dict[str, float]:
    """match_id → minute de la première mort (parties sans mort exclues)."""
    return {mid: min(d.game_ts_ms for d in ds) / 60000
            for mid, ds in deaths_by_match.items() if ds}


def isolated_share(deaths: list[Death], th: Thresholds) -> float | None:
    known = [d for d in deaths if d.dist_closest_ally is not None]
    if not known:
        return None
    return sum(1 for d in known if d.dist_closest_ally > th.r1_ally_distance) / len(known)


def gold_state_shares(deaths: list[Death]) -> tuple[float | None, float | None]:
    """(part des morts équipe DEVANT ≥ +500, part équipe DERRIÈRE ≤ −500)."""
    known = [d for d in deaths if d.gold_diff_at_minute is not None]
    if not known:
        return None, None
    ahead = sum(1 for d in known if d.gold_diff_at_minute >= 500) / len(known)
    behind = sum(1 for d in known if d.gold_diff_at_minute <= -500) / len(known)
    return ahead, behind


def ward_stats(wards_by_match: list[tuple[list[WardEvent], int, int]]
               ) -> tuple[float | None, float | None]:
    """[(wards de la partie, participant_id joueur, durée_s)] →
    (wards posées/min par le joueur, plus long trou sans ward en minutes)."""
    total_wards, total_min, longest_gap = 0, 0.0, 0.0
    for wards, pid, duration_s in wards_by_match:
        mine = sorted(w.ts_ms for w in wards
                      if w.event_type == "PLACED" and w.creator_participant_id == pid)
        total_wards += len(mine)
        total_min += duration_s / 60
        bounds = [0, *mine, duration_s * 1000]
        gap = max(b - a for a, b in zip(bounds, bounds[1:])) / 60000
        longest_gap = max(longest_gap, gap)
    if total_min == 0:
        return None, None
    return total_wards / total_min, longest_gap


def damage_profile(deaths: list[Death]) -> tuple[float | None, float | None]:
    """(part physique, part magique) des dégâts qui ont causé les morts."""
    phys = magic = total = 0
    for d in deaths:
        if d.damage_summary and d.damage_summary.get("total"):
            phys += d.damage_summary.get("physical", 0)
            magic += d.damage_summary.get("magic", 0)
            total += d.damage_summary["total"]
    if total == 0:
        return None, None
    return phys / total, magic / total


def top_killer(deaths: list[Death]) -> tuple[str, int] | None:
    counts: dict[str, int] = {}
    for d in deaths:
        if d.killer_champion:
            counts[d.killer_champion] = counts.get(d.killer_champion, 0) + 1
    if not counts:
        return None
    champ = max(counts, key=counts.get)  # type: ignore[arg-type]
    return champ, counts[champ]


def deadliest_zone(deaths: list[Death]) -> tuple[str, int] | None:
    counts: dict[str, int] = {}
    for d in deaths:
        z = geometry.zone_of(d.x, d.y)
        counts[z] = counts.get(z, 0) + 1
    if not counts:
        return None
    zone = max(counts, key=counts.get)  # type: ignore[arg-type]
    return zone, counts[zone]


# ---------------------------------------------------------------------------
# Le coach : agrégation + constats
# ---------------------------------------------------------------------------

def build_report(conn: sqlite3.Connection,
                 th: Thresholds | None = None) -> CoachReport:
    """Toutes les analyses sur l'ensemble des parties en base."""
    th = th or Thresholds()
    matches = db.list_matches(conn)
    r = CoachReport(n_matches=len(matches))
    if not matches:
        return r

    deaths_by_match = {m.match_id: db.list_deaths(conn, m.match_id) for m in matches}
    all_deaths = [d for ds in deaths_by_match.values() for d in ds]
    r.n_deaths = len(all_deaths)

    r.deaths_by_phase = deaths_by_phase(all_deaths)
    r.cs_slices = cs_per_slice([db.frames_for(conn, m.match_id) for m in matches])
    r.isolated_share = isolated_share(all_deaths, th)
    r.ahead_share, r.behind_share = gold_state_shares(all_deaths)
    r.wards_per_min, r.longest_ward_gap_min = ward_stats(
        [(db.ward_events_for(conn, m.match_id), m.participant_id, m.duration_s)
         for m in matches])
    r.damage_physical_share, r.damage_magic_share = damage_profile(all_deaths)
    r.top_killer = top_killer(all_deaths)
    r.deadliest_zone = deadliest_zone(all_deaths)

    firsts = first_death_minutes(deaths_by_match)
    if firsts:
        r.first_death_avg_min = sum(firsts.values()) / len(firsts)
        wins = [v for mid, v in firsts.items()
                if next(m for m in matches if m.match_id == mid).win]
        losses = [v for mid, v in firsts.items()
                  if not next(m for m in matches if m.match_id == mid).win]
        r.first_death_win_min = sum(wins) / len(wins) if wins else None
        r.first_death_loss_min = sum(losses) / len(losses) if losses else None

    r.insights = _insights(r, matches, all_deaths)
    return r


def _insights(r: CoachReport, matches: list[MatchSummary],
              deaths: list[Death]) -> list[Insight]:
    out: list[Insight] = []
    n = max(1, r.n_deaths)

    # Phase de lane qui coûte cher
    early = r.deaths_by_phase.get("early", 0)
    if r.n_deaths >= 5 and early / n >= 0.4:
        out.append(Insight(
            priority=0.6 + 0.4 * (early / n),
            title="Ta phase de lane te coûte trop cher",
            message="Joue le early plus safe : recule quand ton jungler est loin, "
                    "respecte les niveaux 2 et 6 adverses, et accepte de perdre "
                    "quelques CS plutôt qu'une mort avant 14 min.",
            evidence=f"{early} de tes {r.n_deaths} morts ({round(100 * early / n)} %) "
                     f"arrivent avant la minute {EARLY_END_MIN}.",
            category="lane"))

    # Le farm s'effondre après la lane
    slices = dict(r.cs_slices)
    lane_cs = slices.get("5-10")
    mid_cs = slices.get("15-20")
    if lane_cs and mid_cs and lane_cs > 0 and mid_cs / lane_cs < 0.7:
        out.append(Insight(
            priority=0.75,
            title="Tu arrêtes de farmer après la lane",
            message="Entre deux objectifs, prends les vagues latérales proches de "
                    "ton équipe : un ADC doit continuer à monter son or en mid-game "
                    "— c'est là que se joue ton pic d'items.",
            evidence=f"CS/min {mid_cs:.1f} entre 15 et 20 min contre {lane_cs:.1f} "
                     f"entre 5 et 10 min ({round(100 * (1 - mid_cs / lane_cs))} % de chute).",
            category="farm"))

    # Morts isolées
    if r.isolated_share is not None and r.n_deaths >= 5 and r.isolated_share >= 0.35:
        out.append(Insight(
            priority=0.6 + 0.4 * r.isolated_share,
            title="Tu meurs trop souvent seul",
            message="Avant de bouger, regarde où sont tes alliés : un ADC isolé est "
                    "un kill gratuit. Déplace-toi avec ton support ou sur la même "
                    "moitié de carte que ton équipe.",
            evidence=f"{round(100 * r.isolated_share)} % de tes morts ont lieu à plus "
                     f"de 2 500 unités de tout allié.",
            category="position"))

    # Morts en étant devant (throws)
    if r.ahead_share is not None and r.n_deaths >= 5 and r.ahead_share >= 0.45:
        out.append(Insight(
            priority=0.7,
            title="Tu rends tes avances",
            message="Quand ton équipe mène, joue le score : sécurise vision et "
                    "objectifs au lieu de chercher le kill de plus. Une avance se "
                    "convertit, elle ne se re-mise pas.",
            evidence=f"{round(100 * r.ahead_share)} % de tes morts surviennent alors "
                     f"que ton équipe a plus de 500 d'or d'avance.",
            category="mental"))

    # Vision
    if r.longest_ward_gap_min is not None and r.longest_ward_gap_min >= 6:
        out.append(Insight(
            priority=0.5,
            title="Des trous de vision trop longs",
            message="Garde le réflexe trinket à chaque vague : une ward toutes les "
                    "3-4 minutes minimum, surtout avant de toucher une vague sans "
                    "vision de la jungle adverse.",
            evidence=f"Ton plus long passage sans poser de ward : "
                     f"{r.longest_ward_gap_min:.0f} min "
                     f"({(r.wards_per_min or 0):.2f} ward/min en moyenne).",
            category="vision"))

    # Tueur récurrent
    if r.top_killer and r.n_deaths >= 5 and r.top_killer[1] / n >= 0.35:
        champ, count = r.top_killer
        out.append(Insight(
            priority=0.55,
            title=f"{champ} est ton bourreau",
            message=f"Étudie le pattern de {champ} (cooldowns, pics de puissance, "
                    f"portée d'engage) et adapte ton positionnement quand il est "
                    f"sur la carte — voire ton build défensif.",
            evidence=f"{count} de tes {r.n_deaths} morts "
                     f"({round(100 * count / n)} %) sont créditées à {champ}.",
            category="pattern"))

    # Zone la plus mortelle
    if r.deadliest_zone and r.n_deaths >= 6 and r.deadliest_zone[1] / n >= 0.4:
        zone, count = r.deadliest_zone
        out.append(Insight(
            priority=0.5,
            title=f"{_ZONE_FR.get(zone, zone).capitalize()} est ta zone rouge",
            message="Avant d'entrer dans cette zone, exige de la vision ou un "
                    "allié devant toi — ta heatmap montre que c'est là que tout "
                    "se joue.",
            evidence=f"{count} morts sur {r.n_deaths} dans {_ZONE_FR.get(zone, zone)}.",
            category="position"))

    # Première mort : contraste victoires / défaites
    if (r.first_death_win_min is not None and r.first_death_loss_min is not None
            and r.first_death_win_min - r.first_death_loss_min >= 3):
        out.append(Insight(
            priority=0.65,
            title="Ta première mort décide de tes parties",
            message="Ton objectif de session : repousser ta première mort après la "
                    "minute 14. Quand tu survis plus longtemps, tu gagnes.",
            evidence=f"Première mort en moyenne à la minute "
                     f"{r.first_death_loss_min:.0f} dans tes défaites, contre "
                     f"{r.first_death_win_min:.0f} dans tes victoires.",
            category="mental"))

    # Objectif global morts/partie
    avg_deaths = r.n_deaths / max(1, r.n_matches)
    if r.n_matches >= 3 and avg_deaths > TARGET_MAX_DEATHS:
        out.append(Insight(
            priority=0.45,
            title="L'objectif ≤ 5 morts n'est pas encore là",
            message="Chaque mort évitée vaut plus qu'un kill : avant chaque "
                    "engagement, demande-toi ce que tu gagnes si ça marche — et ce "
                    "que ça coûte si ça rate.",
            evidence=f"{avg_deaths:.1f} morts/partie en moyenne "
                     f"(cible ≤ {TARGET_MAX_DEATHS}).",
            category="mental"))

    out.sort(key=lambda i: -i.priority)
    return out
