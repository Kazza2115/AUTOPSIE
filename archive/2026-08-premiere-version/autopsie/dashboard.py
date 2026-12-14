"""Tableau de bord visuel : un seul fichier HTML autonome, ouvrable en local.

``build_dashboard`` écrit ``out/dashboard.html`` : KPI vs cibles, morts par
partie (barres + ligne de cible), distribution des tags, heatmap cumulée et
une carte détaillée par partie (image + tableau des morts). Toutes les images
sont embarquées en base64 : le fichier se partage tel quel.
"""
from __future__ import annotations

import base64
import html
import io
import sqlite3
from datetime import datetime
from pathlib import Path

from . import coach, db
from .config import Settings
from .coach import CoachReport
from .constants import TARGET_CS_MIN, TARGET_KP, TARGET_MAX_DEATHS
from .mapping import render
from .models import Death, MatchSummary
from .pipeline import MATCH_MAP_NAME, render_match_images
from .report import _fr, _mmss, _pct
from .rules import geometry

_ZONES = {"BASE": "base", "RIVER": "rivière", "TOP": "lane top",
          "MID": "lane mid", "BOT": "lane bot", "JUNGLE": "jungle"}


# ---------------------------------------------------------------------------
# Aides
# ---------------------------------------------------------------------------

def _esc(text: object) -> str:
    return html.escape(str(text))


def _b64(png_bytes: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")


def _b64_image(img) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return _b64(buf.getvalue())


def _date(match: MatchSummary) -> str:
    return datetime.fromtimestamp(match.game_creation_ms / 1000).strftime("%d/%m")


def _top_tag(d: Death) -> tuple[str, str]:
    """(libellé affiché, détail) du tag retenu : validé prioritaire."""
    if d.tag_validated:
        return d.tag_validated, "validé"
    if d.tags_proposed:
        t = d.tags_proposed[0]
        return t.tag, f"proposé — {round(t.confidence * 100)} %"
    return "—", "à valider (aucune règle)"


# ---------------------------------------------------------------------------
# Tuiles KPI
# ---------------------------------------------------------------------------

def _tile(label: str, value: str, target: str | None, ok: bool | None,
          hero: bool = False) -> str:
    status = ""
    if ok is not None and target:
        icon, txt = ("✅", "cible atteinte") if ok else ("❌", "sous la cible")
        status = (f'<div class="tile-target">{icon} {txt} '
                  f'<span class="muted">({_esc(target)})</span></div>')
    cls = "tile hero" if hero else "tile"
    return (f'<div class="{cls}"><div class="tile-label">{_esc(label)}</div>'
            f'<div class="tile-value">{_esc(value)}</div>{status}</div>')


def _tiles(kpi: dict) -> str:
    deaths, cs, kp = kpi["avg_deaths"], kpi["avg_cs_min"], kpi["avg_kp"]
    tiles = [
        _tile("Morts par partie", _fr(deaths), f"≤ {TARGET_MAX_DEATHS}",
              deaths <= TARGET_MAX_DEATHS, hero=True),
        _tile("CS par minute", _fr(cs), f"≥ {_fr(TARGET_CS_MIN)}", cs >= TARGET_CS_MIN),
        _tile("Participation aux kills", _pct(kp), f"≥ {_pct(TARGET_KP)}", kp >= TARGET_KP),
        _tile("Taux de victoire", _pct(kpi["winrate"]), None, None),
        _tile("Part des dégâts", _pct(kpi["avg_dmg_share"]), None, None),
        _tile("Score de vision", _fr(kpi["avg_vision"]), None, None),
    ]
    return '<div class="tiles">' + "".join(tiles) + "</div>"


# ---------------------------------------------------------------------------
# Graphiques SVG (une seule série → une seule teinte, pas de légende)
# ---------------------------------------------------------------------------

def _deaths_chart(matches: list[MatchSummary]) -> str:
    """Barres chronologiques des morts par partie + ligne de cible."""
    ms = list(reversed(matches))            # chronologique gauche → droite
    w, h, pad_l, pad_b, pad_t = 640, 200, 34, 26, 14
    plot_w, plot_h = w - pad_l - 8, h - pad_t - pad_b
    y_max = max(TARGET_MAX_DEATHS + 1, max(m.deaths for m in ms)) + 1
    slot = plot_w / len(ms)
    bar_w = max(4, min(28, slot - 2))       # écart ≥ 2 px entre barres

    def y_of(v: float) -> float:
        return pad_t + plot_h * (1 - v / y_max)

    parts = []
    for gy in range(0, y_max + 1, max(1, y_max // 4)):     # grille discrète
        parts.append(f'<line x1="{pad_l}" y1="{y_of(gy):.1f}" x2="{w - 8}" '
                     f'y2="{y_of(gy):.1f}" class="grid"/>'
                     f'<text x="{pad_l - 6}" y="{y_of(gy) + 4:.1f}" '
                     f'class="tick" text-anchor="end">{gy}</text>')
    ty = y_of(TARGET_MAX_DEATHS)
    parts.append(f'<line x1="{pad_l}" y1="{ty:.1f}" x2="{w - 8}" y2="{ty:.1f}" '
                 f'class="target"/><text x="{w - 10}" y="{ty - 5:.1f}" '
                 f'class="tick" text-anchor="end">cible ≤ {TARGET_MAX_DEATHS}</text>')
    for i, m in enumerate(ms):
        x = pad_l + i * slot + (slot - bar_w) / 2
        top, base_y = y_of(m.deaths), y_of(0)
        bh = max(0.0, base_y - top)
        r = min(3, bar_w / 2, bh)           # extrémité de donnée arrondie
        d = (f"M{x:.1f},{base_y:.1f} v{-(bh - r):.1f} q0,{-r} {r},{-r} "
             f"h{bar_w - 2 * r:.1f} q{r},0 {r},{r} v{bh - r:.1f} z") if bh else ""
        label = (f"{_date(m)} — {m.champion} : {m.deaths} morts "
                 f"({'V' if m.win else 'D'})")
        parts.append(f'<path d="{d}" class="bar"><title>{_esc(label)}</title></path>')
        if len(ms) <= 20:                   # étiquettes d'axe lisibles
            parts.append(f'<text x="{x + bar_w / 2:.1f}" y="{h - 8}" class="tick" '
                         f'text-anchor="middle">{_esc(_date(m))}</text>')
    return (f'<svg viewBox="0 0 {w} {h}" role="img" '
            f'aria-label="Morts par partie">{"".join(parts)}</svg>')


def _tags_chart(counts: dict[str, int]) -> str:
    """Barres horizontales de la distribution des tags (une teinte)."""
    if not counts:
        return '<p class="muted">Aucune mort taggée pour l’instant.</p>'
    w, row_h, pad_l = 640, 30, 210
    h = len(counts) * row_h + 8
    v_max = max(counts.values())
    parts = []
    for i, (tag, n) in enumerate(counts.items()):
        y = i * row_h + 4
        bw = max(3, (w - pad_l - 60) * n / v_max)
        parts.append(
            f'<text x="{pad_l - 8}" y="{y + 15}" class="lbl" text-anchor="end">'
            f'{_esc(tag)}</text>'
            f'<path d="M{pad_l},{y + 3} h{bw - 3:.1f} q3,0 3,3 v16 q0,3 -3,3 '
            f'h{-(bw - 3):.1f} z" class="bar">'
            f'<title>{_esc(tag)} : {n} mort(s)</title></path>'
            f'<text x="{pad_l + bw + 8:.1f}" y="{y + 15}" class="val">{n}</text>')
    return (f'<svg viewBox="0 0 {w} {h}" role="img" '
            f'aria-label="Distribution des tags">{"".join(parts)}</svg>')


# ---------------------------------------------------------------------------
# Cartes par partie
# ---------------------------------------------------------------------------

def _death_rows(deaths: list[Death]) -> str:
    rows = []
    for d in deaths:
        tag, how = _top_tag(d)
        killers = _esc(d.killer_champion or "exécution")
        if d.assist_champions:
            killers += " + " + _esc(", ".join(d.assist_champions))
        rows.append(
            f"<tr><td>{d.death_index}</td><td>{_mmss(d.game_ts_ms)}</td>"
            f"<td>{_ZONES.get(geometry.zone_of(d.x, d.y), '?')}</td>"
            f"<td>{killers}</td><td><strong>{_esc(tag)}</strong> "
            f'<span class="muted">{_esc(how)}</span></td></tr>')
    return "".join(rows)


def _match_card(conn: sqlite3.Connection, settings: Settings,
                m: MatchSummary) -> str:
    deaths = db.list_deaths(conn, m.match_id)
    img_path = Path(settings.out_dir) / m.match_id / MATCH_MAP_NAME
    if not img_path.exists():
        render_match_images(conn, settings, m.match_id)
    img = _b64(img_path.read_bytes())
    result = "Victoire" if m.win else "Défaite"
    table = ("<table><thead><tr><th>#</th><th>Min</th><th>Zone</th>"
             "<th>Tué par</th><th>Tag</th></tr></thead>"
             f"<tbody>{_death_rows(deaths)}</tbody></table>"
             if deaths else '<p class="muted">Aucune mort — partie parfaite.</p>')
    return f"""<details class="match">
<summary><span class="badge {'win' if m.win else 'loss'}">{result}</span>
<strong>{_esc(m.champion)}</strong>
<span class="muted">{_date(m)}/{datetime.fromtimestamp(m.game_creation_ms / 1000).year}
· {m.kills}/{m.deaths}/{m.assists} · {_fr(m.cs_min)} CS/min · KP {_pct(m.kp)}
· patch {_esc(m.patch)} · <code>{_esc(m.match_id)}</code></span></summary>
<div class="match-body"><img src="{img}" alt="Carte des morts — {_esc(m.champion)}"
class="map">{table}</div></details>"""


def _coach_section(r: CoachReport) -> str:
    """Les constats du coach : les 3 premiers en évidence, le reste replié."""
    if not r.insights:
        return ('<p class="muted">Pas encore assez de données pour des constats '
                'fiables — le coach parle à partir de ~5 morts enregistrées.</p>')
    cards = []
    for i, ins in enumerate(r.insights, start=1):
        cards.append(f"""<div class="coach-card">
<div class="coach-rank">{i}</div><div>
<div class="coach-title">{_esc(ins.title)}</div>
<p class="coach-msg">{_esc(ins.message)}</p>
<p class="coach-ev muted">📊 {_esc(ins.evidence)}</p></div></div>""")
    top, rest = cards[:3], cards[3:]
    html_out = "".join(top)
    if rest:
        html_out += (f"<details><summary class='muted'>{len(rest)} autre(s) "
                     f"constat(s)</summary>{''.join(rest)}</details>")
    return html_out


def _analysis_tiles(r: CoachReport) -> str:
    tiles = []
    if r.first_death_avg_min is not None:
        tiles.append(_tile("Première mort (moyenne)",
                           f"min {r.first_death_avg_min:.0f}", None, None))
    if r.isolated_share is not None:
        tiles.append(_tile("Morts isolées (> 2 500 u)",
                           _pct(r.isolated_share), None, None))
    if r.ahead_share is not None:
        tiles.append(_tile("Morts en étant devant", _pct(r.ahead_share), None, None))
    if r.wards_per_min is not None:
        tiles.append(_tile("Wards posées / min", _fr(r.wards_per_min, 2), None, None))
    return '<div class="tiles">' + "".join(tiles) + "</div>" if tiles else ""


def _slices_chart(slices: list[tuple[str, float]]) -> str:
    """CS/min par tranche de 5 min, avec la ligne de cible 7,3."""
    if not slices:
        return '<p class="muted">Pas assez de frames pour découper le farm.</p>'
    w, h, pad_l, pad_b, pad_t = 640, 190, 34, 26, 14
    plot_w, plot_h = w - pad_l - 8, h - pad_t - pad_b
    y_max = max(TARGET_CS_MIN + 1, max(v for _, v in slices)) * 1.15
    slot = plot_w / len(slices)
    bar_w = max(10, min(56, slot - 8))

    def y_of(v: float) -> float:
        return pad_t + plot_h * (1 - v / y_max)

    parts = []
    for gy in range(0, int(y_max) + 1, 2):
        parts.append(f'<line x1="{pad_l}" y1="{y_of(gy):.1f}" x2="{w - 8}" '
                     f'y2="{y_of(gy):.1f}" class="grid"/>'
                     f'<text x="{pad_l - 6}" y="{y_of(gy) + 4:.1f}" class="tick" '
                     f'text-anchor="end">{gy}</text>')
    ty = y_of(TARGET_CS_MIN)
    parts.append(f'<line x1="{pad_l}" y1="{ty:.1f}" x2="{w - 8}" y2="{ty:.1f}" '
                 f'class="target"/><text x="{w - 10}" y="{ty - 5:.1f}" class="tick" '
                 f'text-anchor="end">cible ≥ {_fr(TARGET_CS_MIN)}</text>')
    for i, (label, v) in enumerate(slices):
        x = pad_l + i * slot + (slot - bar_w) / 2
        top, base_y = y_of(v), y_of(0)
        bh = max(0.0, base_y - top)
        rr = min(3, bar_w / 2, bh)
        d = (f"M{x:.1f},{base_y:.1f} v{-(bh - rr):.1f} q0,{-rr} {rr},{-rr} "
             f"h{bar_w - 2 * rr:.1f} q{rr},0 {rr},{rr} v{bh - rr:.1f} z") if bh else ""
        parts.append(f'<path d="{d}" class="bar">'
                     f'<title>{_esc(label)} min : {_fr(v)} CS/min</title></path>'
                     f'<text x="{x + bar_w / 2:.1f}" y="{h - 8}" class="tick" '
                     f'text-anchor="middle">{_esc(label)}</text>')
    return (f'<svg viewBox="0 0 {w} {h}" role="img" '
            f'aria-label="CS par minute par tranche">{"".join(parts)}</svg>')


def _phase_chart(phases: dict[str, int]) -> str:
    labels = [("early", f"early (< {coach.EARLY_END_MIN} min)"),
              ("mid", f"mid ({coach.EARLY_END_MIN}-{coach.MID_END_MIN} min)"),
              ("late", f"late (> {coach.MID_END_MIN} min)")]
    w, row_h, pad_l = 640, 30, 210
    h = len(labels) * row_h + 8
    v_max = max(1, max(phases.get(k, 0) for k, _ in labels))
    parts = []
    for i, (key, label) in enumerate(labels):
        n, y = phases.get(key, 0), i * row_h + 4
        bw = max(3, (w - pad_l - 60) * n / v_max) if n else 0
        bar = (f'<path d="M{pad_l},{y + 3} h{bw - 3:.1f} q3,0 3,3 v16 q0,3 -3,3 '
               f'h{-(bw - 3):.1f} z" class="bar">'
               f'<title>{_esc(label)} : {n} mort(s)</title></path>') if n else ""
        parts.append(f'<text x="{pad_l - 8}" y="{y + 15}" class="lbl" '
                     f'text-anchor="end">{_esc(label)}</text>{bar}'
                     f'<text x="{pad_l + bw + 8:.1f}" y="{y + 15}" class="val">{n}</text>')
    return (f'<svg viewBox="0 0 {w} {h}" role="img" '
            f'aria-label="Morts par phase de jeu">{"".join(parts)}</svg>')


# ---------------------------------------------------------------------------
# Assemblage
# ---------------------------------------------------------------------------

_CSS = """
:root { color-scheme: light;
  --surface: #fcfcfb; --surface-2: #f1f1ee; --border: #e3e2dd;
  --text-1: #0b0b0b; --text-2: #52514e; --muted: #8a887f;
  --series-1: #2a78d6; --grid: #e7e6e1; --target: #8a887f;
  --win: #0a7d43; --loss: #b3382f; }
@media (prefers-color-scheme: dark) { :root { color-scheme: dark;
  --surface: #1a1a19; --surface-2: #242423; --border: #3a3936;
  --text-1: #ffffff; --text-2: #c3c2b7; --muted: #8f8d83;
  --series-1: #3987e5; --grid: #31302e; --target: #8f8d83;
  --win: #3dbf7e; --loss: #e66767; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--surface); color: var(--text-1);
  font: 15px/1.5 system-ui, "Segoe UI", sans-serif; }
main { max-width: 880px; margin: 0 auto; padding: 28px 20px 60px; }
h1 { font-size: 26px; margin: 0 0 2px; } h2 { font-size: 18px; margin: 34px 0 12px; }
.sub, .muted { color: var(--text-2); } .muted { font-weight: normal; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 10px; margin-top: 18px; }
.tile { background: var(--surface-2); border: 1px solid var(--border);
  border-radius: 10px; padding: 12px 14px; }
.tile-label { font-size: 13px; color: var(--text-2); }
.tile-value { font-size: 30px; font-weight: 600; }
.tile.hero .tile-value { font-size: 48px; }
.tile-target { font-size: 12.5px; margin-top: 2px; }
svg { width: 100%; height: auto; display: block; background: var(--surface-2);
  border: 1px solid var(--border); border-radius: 10px; padding: 6px; }
.bar { fill: var(--series-1); } .grid { stroke: var(--grid); stroke-width: 1; }
.target { stroke: var(--target); stroke-width: 1.5; stroke-dasharray: 5 4; }
.tick, .lbl, .val { font: 11.5px system-ui, sans-serif; fill: var(--text-2); }
.lbl { font-size: 12.5px; } .val { fill: var(--text-1); font-weight: 600; }
img.map, img.heat { max-width: 100%; border-radius: 10px;
  border: 1px solid var(--border); }
details.match { background: var(--surface-2); border: 1px solid var(--border);
  border-radius: 10px; margin: 10px 0; padding: 0 14px; }
details.match summary { cursor: pointer; padding: 12px 0; }
.match-body { display: grid; grid-template-columns: 300px 1fr; gap: 16px;
  padding: 4px 0 16px; align-items: start; }
@media (max-width: 700px) { .match-body { grid-template-columns: 1fr; } }
.badge { font-size: 12px; padding: 2px 8px; border-radius: 99px;
  border: 1px solid var(--border); margin-right: 6px; }
.badge.win { color: var(--win); } .badge.loss { color: var(--loss); }
table { border-collapse: collapse; width: 100%; font-size: 13.5px; }
th { text-align: left; color: var(--text-2); font-weight: 600; }
th, td { padding: 5px 8px; border-bottom: 1px solid var(--border);
  font-variant-numeric: tabular-nums; }
.coach-card { display: flex; gap: 14px; background: var(--surface-2);
  border: 1px solid var(--border); border-left: 4px solid var(--series-1);
  border-radius: 10px; padding: 14px 16px; margin: 10px 0; }
.coach-rank { font-size: 22px; font-weight: 700; color: var(--series-1);
  min-width: 26px; }
.coach-title { font-weight: 600; font-size: 16px; }
.coach-msg { margin: 4px 0; } .coach-ev { margin: 0; font-size: 13px; }
footer { margin-top: 40px; font-size: 13px; color: var(--muted); }
"""


def build_dashboard(conn: sqlite3.Connection, settings: Settings) -> Path:
    """Écrit ``out/dashboard.html`` (autonome, images embarquées). → chemin."""
    out = Path(settings.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "dashboard.html"
    matches = db.list_matches(conn)
    generated = datetime.now().strftime("%d/%m/%Y à %H:%M")
    since = f" · suivi depuis le {_esc(settings.since)}" if settings.since else ""

    if not matches:
        body = ("<p>Aucune partie en base : lancer <code>autopsie ingest</code> "
                "(ou <code>autopsie demo</code>) d’abord.</p>")
    else:
        kpi = db.kpi_summary(conn)
        counts = db.tag_counts(conn)
        coach_r = coach.build_report(conn, settings.thresholds)
        heat = _b64_image(render.render_heatmap(
            db.all_death_points(conn), settings.assets_dir))
        dominant = ""
        if counts:
            vals = list(counts.values())
            if len(vals) == 1 or vals[0] > vals[1]:
                dominant = (f"<p><strong>Pattern dominant : "
                            f"{_esc(next(iter(counts)))}</strong> — ton leak n°1, "
                            f"à travailler en priorité.</p>")
            else:
                dominant = ("<p>Pas encore de pattern dominant (égalité en tête) "
                            "— continue d’accumuler des parties taggées.</p>")
        body = f"""
{_tiles(kpi)}
{_analysis_tiles(coach_r)}
<h2>🎯 Le coach — constats prioritaires</h2>
{_coach_section(coach_r)}
<h2>Morts par partie</h2>
{_deaths_chart(matches)}
<h2>Discipline de farm — CS/min par tranche de 5 min</h2>
{_slices_chart(coach_r.cs_slices)}
<h2>Quand je meurs — morts par phase de jeu</h2>
{_phase_chart(coach_r.deaths_by_phase)}
<h2>Pourquoi je meurs — distribution des tags</h2>
{dominant}
{_tags_chart(counts)}
<h2>Où je meurs — heatmap cumulée ({sum(m.deaths for m in matches)} morts)</h2>
<img src="{heat}" alt="Heatmap cumulée des morts" class="heat">
<h2>Les parties ({len(matches)})</h2>
<p class="muted">Clique sur une partie pour ouvrir sa carte et le détail des morts.</p>
{"".join(_match_card(conn, settings, m) for m in matches)}
"""

    doc = f"""<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AUTOPSIE — Tableau de bord</title><style>{_CSS}</style></head>
<body><main>
<h1>AUTOPSIE</h1>
<p class="sub">{_esc(settings.riot_id)} · classées soloQ{since}
· généré le {generated}</p>
{body}
<footer>Garde-fou (GDD §12) : si maintenir l’outil prend plus de temps que la
review manuelle, c’est un échec — à relire avant chaque ajout de feature.</footer>
</main></body></html>"""
    path.write_text(doc, encoding="utf-8")
    return path
