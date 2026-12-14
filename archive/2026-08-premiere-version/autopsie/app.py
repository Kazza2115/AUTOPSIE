"""Lancement « une touche » : tout le pipeline sans aucune commande.

Point d'entrée du double-clic (``AUTOPSIE.bat`` ou l'exécutable PyInstaller) :
vérifie la config, demande la clé Riot UNE fois (mémorisée dans
``riot_api_key.txt``), ingère les nouvelles parties, régénère le tableau de
bord et l'ouvre dans le navigateur. Tout échec s'affiche en clair et la
fenêtre attend Entrée avant de se fermer.
"""
from __future__ import annotations

import os
import shutil
import sys
import webbrowser
from pathlib import Path

INGEST_COUNT = 50


def base_dir() -> Path:
    """Dossier de travail : celui de l'exécutable (gelé) ou du dépôt."""
    if getattr(sys, "frozen", False):          # PyInstaller
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def ensure_config(root: Path) -> None:
    cfg = root / "config.toml"
    if cfg.exists():
        return
    # L'exemple vit à côté du code en checkout, mais dans le dossier
    # d'extraction temporaire (_MEIPASS) pour l'exécutable PyInstaller.
    candidates = [root / "config.toml.example"]
    if getattr(sys, "_MEIPASS", None):
        candidates.append(Path(sys._MEIPASS) / "config.toml.example")
    for example in candidates:
        if example.exists():
            shutil.copy(example, cfg)
            print(f"Config créée : {cfg.name} (Riot ID et date de début par défaut).")
            return


def ensure_api_key(root: Path) -> bool:
    """→ True si une clé est disponible (env, fichier, ou saisie mémorisée)."""
    if os.environ.get("RIOT_API_KEY"):
        return True
    key_file = root / "riot_api_key.txt"
    if key_file.exists() and key_file.read_text(encoding="utf-8").strip():
        return True
    print("\nPremière utilisation : il me faut ta clé API Riot.")
    print("→ https://developer.riotgames.com (Development API Key, RGAPI-...)")
    print("  Rappel : la clé de développement expire toutes les 24 h.\n")
    key = input("Colle ta clé ici (ou Entrée pour passer l'ingestion) : ").strip()
    if not key:
        return False
    key_file.write_text(key + "\n", encoding="utf-8")
    print(f"Clé mémorisée dans {key_file.name} (fichier local, jamais versionné).")
    return True


def run() -> int:
    root = base_dir()
    os.chdir(root)
    print("=" * 56)
    print("  AUTOPSIE — autopsie de tes parties classées")
    print("=" * 56)
    ensure_config(root)

    from .cli import main as cli_main   # import tardif : après chdir

    if ensure_api_key(root):
        print(f"\n[1/2] Ingestion des parties (max {INGEST_COUNT})…")
        code = cli_main(["ingest", "--count", str(INGEST_COUNT)])
        if code != 0:
            print("\n⚠ L'ingestion a rencontré un problème (clé expirée ?).")
            print("  Le tableau de bord sera généré avec les parties déjà en base.")
    else:
        print("\nIngestion sautée (pas de clé) — tableau de bord sur la base actuelle.")

    print("\n[2/2] Génération du tableau de bord…")
    code = cli_main(["dashboard"])
    dashboard = root / "out" / "dashboard.html"
    if code == 0 and dashboard.exists():
        webbrowser.open(dashboard.resolve().as_uri())
        print(f"\n✔ Ouvert dans ton navigateur : {dashboard}")
    return code


def main() -> int:
    try:
        return run()
    except Exception as exc:  # noqa: BLE001 — tout doit rester lisible à l'écran
        print(f"\n✖ Erreur : {exc}")
        return 1
    finally:
        try:
            input("\nAppuie sur Entrée pour fermer…")
        except EOFError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
