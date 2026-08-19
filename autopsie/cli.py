"""CLI d'AUTOPSIE (argparse) — point d'entrée ``autopsie``.

Sous-commandes du contrat ARCHITECTURE.md : init, ingest, demo, report,
heatmap, validate, refresh-tags, serve. ``main()`` renvoie un code de
sortie entier (0 = succès).
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import db, pipeline, report
from .config import Settings, load_settings
from .constants import ALL_TAGS, TAG_MISPLAY
from .models import Death

CONFIG_EXAMPLE = Path("config.toml.example")
CONFIG_PATH = Path("config.toml")

_MINIMAL_CONFIG = """\
# Configuration AUTOPSIE — voir config.toml.example du dépôt pour le détail.
[riot]
game_name = "Somalien Affamé"
tag_line = "STP"

[paths]
db = "data/autopsie.sqlite3"
assets = "assets"
out = "out"
"""


# ---------------------------------------------------------------------------
# Sous-commandes
# ---------------------------------------------------------------------------

def cmd_init(args: argparse.Namespace, settings: Settings) -> int:
    """Crée la base + ``config.toml`` depuis l'exemple (s'il existe)."""
    conn = db.connect(settings.db_path)
    conn.close()
    print(f"Base initialisée : {settings.db_path}")
    if CONFIG_PATH.exists():
        print(f"Configuration existante conservée : {CONFIG_PATH}")
    elif CONFIG_EXAMPLE.exists():
        shutil.copy(CONFIG_EXAMPLE, CONFIG_PATH)
        print(f"Configuration créée depuis l'exemple : {CONFIG_PATH}")
    else:
        CONFIG_PATH.write_text(_MINIMAL_CONFIG, encoding="utf-8")
        print(f"Configuration minimale créée : {CONFIG_PATH}")
    return 0


def cmd_ingest(args: argparse.Namespace, settings: Settings) -> int:
    """Ingestion via API Riot, ou hors-ligne avec ``--from-files M T``."""
    conn = db.connect(settings.db_path)
    try:
        if args.from_files:
            match_path, timeline_path = (Path(p) for p in args.from_files)
            match_dto = json.loads(match_path.read_text(encoding="utf-8"))
            timeline_dto = json.loads(timeline_path.read_text(encoding="utf-8"))
            match = pipeline.process_match(conn, settings, match_dto, timeline_dto)
            print(f"Partie ingérée : {match.match_id} ({match.champion})")
            return 0

        from .ingest.riot import RiotIngestor  # import tardif : IO réseau
        ingestor = RiotIngestor(settings)
        puuid = ingestor.resolve_puuid()
        match_ids = ingestor.fetch_match_ids(count=args.count)
        n_new, n_err = 0, 0
        for match_id in match_ids:
            if db.match_exists(conn, match_id):
                continue
            # une partie fautive (timeline manquante, DTO atypique…) ne doit
            # pas avorter tout le lot : on signale et on continue.
            try:
                match_dto, timeline_dto = ingestor.fetch_match(match_id)
                match = pipeline.process_match(
                    conn, settings, match_dto, timeline_dto, puuid=puuid)
            except Exception as exc:  # noqa: BLE001 — robustesse du lot
                print(f"Échec sur {match_id} : {exc}", file=sys.stderr)
                n_err += 1
                continue
            print(f"Partie ingérée : {match.match_id} ({match.champion})")
            n_new += 1
        print(f"{n_new} nouvelle(s) partie(s) sur {len(match_ids)} listée(s)"
              + (f", {n_err} en échec." if n_err else "."))
        return 0 if n_err == 0 else 1
    finally:
        conn.close()


def _demo_dtos() -> tuple[dict, dict]:
    """Charge ``tests.factories.demo_game`` (import tardif, fallback sys.path).

    Le paquet ``tests`` n'est pas installé : si l'import échoue, la racine du
    dépôt (parent de ``autopsie/``) est ajoutée à ``sys.path``.
    """
    try:
        from tests.factories import demo_game
    except ImportError:
        root = Path(__file__).resolve().parent.parent
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from tests.factories import demo_game
    return demo_game()


def cmd_demo(args: argparse.Namespace, settings: Settings) -> int:
    """Ingestion de la partie de démonstration + rapports (offline)."""
    match_dto, timeline_dto = _demo_dtos()
    conn = db.connect(settings.db_path)
    try:
        match = pipeline.process_match(conn, settings, match_dto, timeline_dto)
        match_report = report.build_match_report(conn, settings, match.match_id)
        global_report = report.build_global_report(conn, settings)
    finally:
        conn.close()
    print(f"Partie de démonstration ingérée : {match.match_id} ({match.champion})")
    print(f"Dossier d'autopsie : {match_report}")
    print(f"Rapport global : {global_report}")
    return 0


def cmd_report(args: argparse.Namespace, settings: Settings) -> int:
    """(Re)génère les rapports : une partie, ou toutes + le global."""
    conn = db.connect(settings.db_path)
    try:
        if args.match_id:
            if db.get_match(conn, args.match_id) is None:
                print(f"Partie inconnue : {args.match_id}", file=sys.stderr)
                return 1
            print(report.build_match_report(conn, settings, args.match_id))
            return 0
        # --all (ou aucun argument) : tous les dossiers + le rapport global
        matches = db.list_matches(conn)
        if not matches:
            print("Aucune partie en base : lancer `autopsie ingest` ou "
                  "`autopsie demo` d'abord.", file=sys.stderr)
            return 1
        for match in matches:
            print(report.build_match_report(conn, settings, match.match_id))
        print(report.build_global_report(conn, settings))
        return 0
    finally:
        conn.close()


def cmd_heatmap(args: argparse.Namespace, settings: Settings) -> int:
    """Heatmap cumulée des morts → ``out/heatmap.png``."""
    from .mapping import render  # import tardif : Pillow

    conn = db.connect(settings.db_path)
    try:
        points = db.all_death_points(conn, last_n_matches=args.last)
    finally:
        conn.close()
    out_dir = Path(settings.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / report.HEATMAP_NAME
    render.render_heatmap(points, settings.assets_dir).save(path)
    print(f"Heatmap ({len(points)} mort(s)) : {path}")
    return 0


def cmd_dashboard(args: argparse.Namespace, settings: Settings) -> int:
    """Tableau de bord HTML autonome → ``out/dashboard.html``."""
    from .dashboard import build_dashboard  # import tardif : Pillow

    conn = db.connect(settings.db_path)
    try:
        path = build_dashboard(conn, settings)
    finally:
        conn.close()
    print(f"Tableau de bord : {path}")
    print("Ouvre-le dans ton navigateur (double-clic, ou `start` sous Windows).")
    return 0


def _print_death_context(death: Death) -> None:
    """Affiche le contexte d'une mort pour la boucle de validation."""
    minute, second = divmod(death.game_ts_ms // 1000, 60)
    killer = death.killer_champion or "exécution"
    if death.assist_champions:
        killer += " + " + ", ".join(death.assist_champions)
    print(f"\n--- Mort {death.death_index} — {minute:02d}:{second:02d} — "
          f"tué par {killer} ---")
    if death.dist_closest_ally is not None:
        print(f"    allié le + proche : {death.closest_ally_champion or '?'} "
              f"à {death.dist_closest_ally:.0f} u")
    if death.gold_diff_at_minute is not None:
        print(f"    or d'équipe : {death.gold_diff_at_minute:+d}")
    if death.tags_proposed:
        print("    tags proposés :")
        for tag in death.tags_proposed:
            num = ALL_TAGS.index(tag.tag) + 1 if tag.tag in ALL_TAGS else "?"
            print(f"      [{num}] {tag.tag} — {tag.confidence * 100:.0f} % "
                  f"({tag.rule}) : {tag.details}")
    else:
        print("    aucun tag proposé")
    if death.tag_validated:
        print(f"    déjà validé : {death.tag_validated}")


def cmd_validate(args: argparse.Namespace, settings: Settings) -> int:
    """Boucle interactive : un tag par mort, lu sur stdin (testable en pipe).

    Saisie : ``v`` = valider le tag de tête, ``m`` = Misplay mécanique,
    ``1``..``n`` = numéro dans ALL_TAGS, ``s`` = passer, ``q`` = quitter.
    """
    conn = db.connect(settings.db_path)
    try:
        if db.get_match(conn, args.match_id) is None:
            print(f"Partie inconnue : {args.match_id}", file=sys.stderr)
            return 1
        deaths = db.list_deaths(conn, args.match_id)
        if not deaths:
            print("Aucune mort à valider sur cette partie.")
            return 0
        menu = " · ".join(f"[{i}] {tag}" for i, tag in enumerate(ALL_TAGS, 1))
        print(f"Validation de {args.match_id} — {len(deaths)} mort(s).")
        print(f"Tags : {menu}")
        print("Saisie : v = tag de tête · m = Misplay mécanique · "
              "numéro = tag de ALL_TAGS · s = passer · q = quitter")
        n_validated = 0
        for death in deaths:
            _print_death_context(death)
            try:
                answer = input("> ").strip().lower()
            except EOFError:
                break
            if answer == "q":
                break
            if answer in ("", "s"):
                continue
            if answer == "v":
                if not death.tags_proposed:
                    print("    pas de tag de tête : mort passée")
                    continue
                tag = death.tags_proposed[0].tag
            elif answer == "m":
                tag = TAG_MISPLAY
            elif answer.isdigit() and 1 <= int(answer) <= len(ALL_TAGS):
                tag = ALL_TAGS[int(answer) - 1]
            else:
                print(f"    saisie inconnue ({answer!r}) : mort passée")
                continue
            db.validate_death(conn, death.id, tag)
            n_validated += 1
            print(f"    validé : {tag}")
        print(f"\n{n_validated} mort(s) validée(s).")
        return 0
    finally:
        conn.close()


def cmd_refresh_tags(args: argparse.Namespace, settings: Settings) -> int:
    """Ré-applique les règles sur toutes les parties (après calibrage)."""
    conn = db.connect(settings.db_path)
    try:
        n = pipeline.refresh_tags(conn, settings)
    finally:
        conn.close()
    print(f"{n} mort(s) re-taggée(s).")
    return 0


def cmd_serve(args: argparse.Namespace, settings: Settings) -> int:
    """Sert l'API locale FastAPI via uvicorn (bloquant)."""
    import uvicorn  # import tardif : serveur uniquement

    from .api.server import create_app
    app = create_app(settings.db_path, settings)
    uvicorn.run(app, host="127.0.0.1", port=args.port)
    return 0


# ---------------------------------------------------------------------------
# Parseur et entrée
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autopsie",
        description="AUTOPSIE — review post-game semi-automatique (API-first).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="crée la base + config.toml depuis l'exemple")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("ingest", help="ingère des parties (API Riot ou fichiers)")
    p.add_argument("--count", type=int, default=50,
                   help="nombre de parties à lister via l'API (défaut 50)")
    p.add_argument("--from-files", nargs=2, metavar=("MATCH", "TIMELINE"),
                   help="DTO JSON locaux (hors-ligne) : match puis timeline")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("demo", help="ingère la partie de démonstration (offline)")
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("report", help="(re)génère les rapports Markdown")
    g = p.add_mutually_exclusive_group()
    g.add_argument("match_id", nargs="?", default=None,
                   help="partie ciblée (sinon --all)")
    g.add_argument("--all", action="store_true",
                   help="toutes les parties + rapport global (défaut)")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("heatmap", help="heatmap cumulée des morts (PNG)")
    p.add_argument("--last", type=int, default=None, metavar="N",
                   help="limiter aux N dernières parties")
    p.set_defaults(func=cmd_heatmap)

    p = sub.add_parser("dashboard",
                       help="tableau de bord visuel HTML (autonome, partageable)")
    p.set_defaults(func=cmd_dashboard)

    p = sub.add_parser("validate", help="boucle interactive de validation des tags")
    p.add_argument("match_id", help="partie à valider")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("refresh-tags", help="ré-applique les règles sur tout")
    p.set_defaults(func=cmd_refresh_tags)

    p = sub.add_parser("serve", help="API locale FastAPI (uvicorn)")
    p.add_argument("--port", type=int, default=8877)
    p.set_defaults(func=cmd_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée : parse, charge la config, exécute. → code de sortie."""
    args = build_parser().parse_args(argv)
    settings = load_settings()
    try:
        return args.func(args, settings)
    except Exception as exc:  # erreur métier → message court, code 1
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
