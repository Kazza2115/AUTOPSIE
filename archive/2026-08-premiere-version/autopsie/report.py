"""Rapports Markdown en français : dossier d'autopsie par partie + global.

``build_match_report`` écrit ``out/<match_id>/autopsie.md`` (en-tête KPI puis
une fiche par mort) ; ``build_global_report`` écrit ``out/rapport-global.md``
et ``out/heatmap.png`` (KPI vs cibles, distribution des tags, tendance).
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from . import db
from .config import Settings
from .constants import TARGET_CS_MIN, TARGET_KP, TARGET_MAX_DEATHS
from .mapping import render
from .models import Death, MatchSummary
from .pipeline import MATCH_MAP_NAME, render_match_images
from .rules import geometry

HEATMAP_NAME = "heatmap.png"
GLOBAL_REPORT_NAME = "rapport-global.md"

# Libellés français des zones de geometry.zone_of
_ZONE_LABELS = {
    "BASE": "base", "RIVER": "rivière", "TOP": "lane top",
    "MID": "lane mid", "BOT": "lane bot", "JUNGLE": "jungle",
}


# ---------------------------------------------------------------------------
# Aides de formatage (fr)
# ---------------------------------------------------------------------------

def _fr(value: float, decimals: int = 1) -> str:
    """Nombre décimal à la française : 7.3 → "7,3"."""
    return f"{value:.{decimals}f}".replace(".", ",")


def _pct(ratio: float) -> str:
    """Ratio 0-1 → pourcentage entier : 0.6 → "60 %"."""
    return f"{ratio * 100:.0f} %"


def _mmss(ts_ms: int) -> str:
    """Timestamp de jeu → "mm:ss"."""
    minutes, seconds = divmod(int(ts_ms) // 1000, 60)
    return f"{minutes:02d}:{seconds:02d}"


def _check(ok: bool) -> str:
    return "✅" if ok else "❌"


def _zone_label(x: float, y: float) -> str:
    zone = geometry.zone_of(x, y)
    return f"{_ZONE_LABELS.get(zone, zone)} ({zone})"


def _date_fr(game_creation_ms: int) -> str:
    return datetime.fromtimestamp(game_creation_ms / 1000).strftime("%d/%m/%Y")


# ---------------------------------------------------------------------------
# Fiche par mort
# ---------------------------------------------------------------------------

def _damage_lines(death: Death) -> list[str]:
    ds = death.damage_summary
    if not ds:
        return ["- Dégâts reçus : données indisponibles"]
    sources = ", ".join(
        f"{s['name']} {s['total']}" for s in ds.get("par_source", []))
    return [
        f"- Dégâts reçus : **{ds.get('total', 0)}** "
        f"(physiques {ds.get('physical', 0)}, magiques {ds.get('magic', 0)}, "
        f"bruts {ds.get('true', 0)})",
        f"  - Par source : {sources or '—'}",
    ]


def _death_sheet(death: Death) -> list[str]:
    """Fiche Markdown d'une mort (contrat ARCHITECTURE.md §Rapports)."""
    lines = [
        f"### Mort {death.death_index} — {_mmss(death.game_ts_ms)} — "
        f"{_zone_label(death.x, death.y)}",
        "",
    ]
    if death.killer_champion:
        killer = f"**{death.killer_champion}**"
        if death.assist_champions:
            killer += " (+ " + ", ".join(death.assist_champions) + ")"
        lines.append(f"- Tué par : {killer} — {death.n_killers} tueur(s) crédité(s)")
    else:
        lines.append("- Exécution (tour / sbires), aucun tueur crédité")
    lines.extend(_damage_lines(death))
    if death.gold_diff_at_minute is not None:
        lines.append(f"- Or d'équipe à la minute : **{death.gold_diff_at_minute:+d}**")
    if death.dist_closest_ally is not None:
        lines.append(
            f"- Allié le + proche : {death.closest_ally_champion or '?'} "
            f"à {death.dist_closest_ally:.0f} u")
    if death.tags_proposed:
        lines.append("- Tags proposés :")
        for tag in death.tags_proposed:
            lines.append(
                f"  - **{tag.tag}** — confiance {_pct(tag.confidence)} "
                f"({tag.rule}) : {tag.details}")
    else:
        lines.append("- Tags proposés : aucun (à revoir manuellement / M7)")
    lines.append(
        f"- Tag validé : **{death.tag_validated}**" if death.tag_validated
        else "- Tag validé : — (en attente de validation)")
    if death.note:
        lines.append(f"- Note : {death.note}")
    lines.extend(["", f"![Mort {death.death_index}](mort_{death.death_index}.png)", ""])
    return lines


# ---------------------------------------------------------------------------
# Rapport de partie
# ---------------------------------------------------------------------------

def _match_header(match: MatchSummary) -> list[str]:
    result = "Victoire" if match.win else "Défaite"
    return [
        f"# Dossier d'autopsie — {match.match_id}",
        "",
        f"**{match.champion}** ({match.role}) — **{result}** — "
        f"{_mmss(match.duration_s * 1000)} — patch {match.patch} — "
        f"{_date_fr(match.game_creation_ms)}",
        "",
        "| KPI | Valeur | Cible | Statut |",
        "|---|---|---|---|",
        f"| KDA | {match.kills}/{match.deaths}/{match.assists} | — | — |",
        f"| Morts | {match.deaths} | ≤ {TARGET_MAX_DEATHS} | "
        f"{_check(match.deaths <= TARGET_MAX_DEATHS)} |",
        f"| CS/min | {_fr(match.cs_min)} | ≥ {_fr(TARGET_CS_MIN)} | "
        f"{_check(match.cs_min >= TARGET_CS_MIN)} |",
        f"| Participation aux kills | {_pct(match.kp)} | ≥ {_pct(TARGET_KP)} | "
        f"{_check(match.kp >= TARGET_KP)} |",
        f"| Part des dégâts | {_pct(match.dmg_share)} | — | — |",
        f"| Score de vision | {match.vision_score} | — | — |",
        "",
        f"![Carte de la partie]({MATCH_MAP_NAME})",
        "",
        ("## Aucune mort" if match.deaths == 0 else
         "## La mort, en détail" if match.deaths == 1 else
         f"## Les {match.deaths} morts, une par une"),
        "",
    ]


def build_match_report(conn: sqlite3.Connection, settings: Settings,
                       match_id: str) -> Path:
    """Écrit ``out/<match_id>/autopsie.md`` (dossier d'autopsie). → chemin."""
    match = db.get_match(conn, match_id)
    if match is None:
        raise KeyError(f"partie inconnue : {match_id}")
    deaths = db.list_deaths(conn, match_id)

    lines = _match_header(match)
    if not deaths:
        lines.append("Aucune mort enregistrée — partie parfaite ou données manquantes.")
    for death in deaths:
        lines.extend(_death_sheet(death))

    out_dir = Path(settings.out_dir) / match_id
    out_dir.mkdir(parents=True, exist_ok=True)
    # Le rapport référence carte.png / mort_N.png : les régénérer si absents
    # (out/ nettoyé, base copiée sur une autre machine…) — pas de lien mort.
    expected = [out_dir / MATCH_MAP_NAME] + [
        out_dir / f"mort_{d.death_index}.png" for d in deaths]
    if not all(p.exists() for p in expected):
        render_match_images(conn, settings, match_id)
    path = out_dir / "autopsie.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Rapport global
# ---------------------------------------------------------------------------

def _kpi_table(kpi: dict) -> list[str]:
    return [
        "| KPI | Moyenne | Cible | Statut |",
        "|---|---|---|---|",
        f"| Morts / partie | {_fr(kpi['avg_deaths'])} | ≤ {TARGET_MAX_DEATHS} | "
        f"{_check(kpi['avg_deaths'] <= TARGET_MAX_DEATHS)} |",
        f"| CS/min | {_fr(kpi['avg_cs_min'])} | ≥ {_fr(TARGET_CS_MIN)} | "
        f"{_check(kpi['avg_cs_min'] >= TARGET_CS_MIN)} |",
        f"| Participation aux kills | {_pct(kpi['avg_kp'])} | ≥ {_pct(TARGET_KP)} | "
        f"{_check(kpi['avg_kp'] >= TARGET_KP)} |",
        f"| Part des dégâts | {_pct(kpi['avg_dmg_share'])} | — | — |",
        f"| Score de vision | {_fr(kpi['avg_vision'])} | — | — |",
        f"| Taux de victoire | {_pct(kpi['winrate'])} | — | — |",
    ]


def _trend_lines(kpi: dict) -> list[str]:
    trend = kpi.get("deaths_trend")
    if trend is None:
        return ["Pas assez de parties pour mesurer une tendance (≥ 2 requises)."]
    arrow = "en baisse 📉 (bien)" if trend < 0 else (
        "en hausse 📈 (à surveiller)" if trend > 0 else "stable")
    return [
        f"Écart moitié récente vs moitié ancienne : **{_fr(trend)}** mort(s)/partie "
        f"— tendance {arrow}."
    ]


def _tag_lines(counts: dict[str, int]) -> list[str]:
    if not counts:
        return ["Aucune mort taggée pour l'instant."]
    dominant, n = next(iter(counts.items()))
    total = sum(counts.values())
    runner_up = list(counts.values())[1] if len(counts) > 1 else 0
    headline = (
        f"**Pattern dominant : {dominant}** — {n} mort(s) sur {total} taggée(s)."
        if n > runner_up else
        f"Pas encore de pattern dominant (égalité en tête) — {total} mort(s) taggée(s)."
    )
    lines = [
        headline,
        "",
        "| Tag | Morts |",
        "|---|---|",
    ]
    lines.extend(f"| {tag} | {count} |" for tag, count in counts.items())
    return lines


def build_global_report(conn: sqlite3.Connection, settings: Settings) -> Path:
    """Écrit ``out/rapport-global.md`` + ``out/heatmap.png``. → chemin du MD."""
    out_dir = Path(settings.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Heatmap cumulée des morts (M6)
    points = db.all_death_points(conn)
    render.render_heatmap(points, settings.assets_dir).save(out_dir / HEATMAP_NAME)

    matches = db.list_matches(conn)
    kpi = db.kpi_summary(conn)
    lines = ["# Rapport global — AUTOPSIE", ""]
    if not matches:
        lines.append("Aucune partie en base : lancer `autopsie ingest` ou `autopsie demo`.")
    else:
        lines.extend([
            f"{kpi['n_matches']} partie(s) analysée(s).",
            "",
            "## KPI vs cibles",
            "",
            *_kpi_table(kpi),
            "",
            "## Distribution des tags",
            "",
            *_tag_lines(db.tag_counts(conn)),
            "",
            "## Tendance morts / partie",
            "",
            *_trend_lines(kpi),
            "",
            "## Heatmap cumulée des morts",
            "",
            f"![Heatmap des morts]({HEATMAP_NAME})",
            "",
            "## Parties",
            "",
            "| Date | Partie | Champion | Résultat | KDA | CS/min | KP |",
            "|---|---|---|---|---|---|---|",
        ])
        lines.extend(
            f"| {_date_fr(m.game_creation_ms)} | {m.match_id} | {m.champion} | "
            f"{'Victoire' if m.win else 'Défaite'} | "
            f"{m.kills}/{m.deaths}/{m.assists} | {_fr(m.cs_min)} | {_pct(m.kp)} |"
            for m in matches
        )

    path = out_dir / GLOBAL_REPORT_NAME
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
