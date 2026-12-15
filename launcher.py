#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Lanceur Autopsie — la coquille stable qui devient Autopsie.exe.

Rôle, dans l'ordre, à chaque double-clic :
  1. Se mettre à jour : si update.json pointe vers une source (un dépôt
     GitHub, par exemple), compare les versions et remplace autopsie.py
     tout seul. L'exe, lui, ne change jamais.
  2. Bootstrap : si autopsie.py manque à côté de l'exe, le télécharge.
  3. Lancer tout : ouvre le dashboard s'il existe, puis démarre le mode
     coach (pings, stop-loss, champ select). Tout argument passé à l'exe
     est transmis tel quel (ex. : `Autopsie.exe --demo`).

Compilé avec PyInstaller (--onefile), il EMBARQUE Python : une fois l'exe
forgé, plus rien d'autre n'est nécessaire sur la machine.
"""

__version__ = "1.4"

import json
import os
import runpy
import sys
import urllib.request
import webbrowser
from pathlib import Path

# --- Vital pour PyInstaller : l'exe fige la bibliothèque standard au moment
# de la compilation, mais le cerveau (autopsie.py) est chargé à chaud — ses
# imports sont invisibles à l'usine. On déclare donc ici TOUT ce que le
# cerveau utilise (et quelques réserves pour l'avenir).
import base64            # noqa: F401
import csv               # noqa: F401  (réserve)
import ctypes            # noqa: F401  (console réduite, fenêtre app)
import datetime          # noqa: F401
import html              # noqa: F401  (réserve)
import http.server       # noqa: F401
import random            # noqa: F401
import shutil            # noqa: F401
import socketserver      # noqa: F401
import sqlite3           # noqa: F401
import ssl               # noqa: F401
import statistics        # noqa: F401  (réserve)
import subprocess        # noqa: F401
import threading         # noqa: F401  (réserve)
import time              # noqa: F401
import urllib.error      # noqa: F401
import urllib.parse      # noqa: F401


def base_dir() -> Path:
    if getattr(sys, "frozen", False):          # lancé en .exe PyInstaller
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


BASE = base_dir()
CERVEAU = BASE / "autopsie.py"
UPDATE_FILE = BASE / "update.json"             # {"url": "https://…/main/"}
URL_DEFAUT = "https://raw.githubusercontent.com/Kazza2115/autopsie/main/"


def _get(url: str, binaire: bool = False):
    with urllib.request.urlopen(url, timeout=12) as r:
        data = r.read()
        return data if binaire else data.decode("utf-8")


def version_locale():
    try:
        for ligne in CERVEAU.read_text(encoding="utf-8",
                                       errors="ignore").splitlines():
            if ligne.startswith("__version__"):
                return ligne.split('"')[1]
    except Exception:
        pass
    return None


def mettre_a_jour():
    """Compare version.json distante et __version__ local ; remplace si neuf."""
    try:
        url = ""
        if UPDATE_FILE.exists():
            url = json.loads(
                UPDATE_FILE.read_text(encoding="utf-8")).get("url", "")
        url = (url or "").strip() or URL_DEFAUT   # l'exe seul se débrouille
        if not url.endswith("/"):
            url += "/"
        distante = json.loads(_get(url + "version.json")).get("version")
        locale = version_locale()
        if not CERVEAU.exists():
            print(f"Première installation — téléchargement du cerveau "
                  f"(autopsie.py v{distante})…")
        elif distante and distante != locale:
            print(f"Mise à jour disponible : v{locale or '?'} → v{distante}…")
        else:
            return
        code = _get(url + "autopsie.py", binaire=True)
        tmp = BASE / "autopsie.py.new"
        tmp.write_bytes(code)
        os.replace(tmp, CERVEAU)
        if not UPDATE_FILE.exists():               # l'install se documente
            UPDATE_FILE.write_text(json.dumps({"url": url}),
                                   encoding="utf-8")
        meta_p = BASE / "meta.json"                # la meta du patch aussi
        if not meta_p.exists():
            try:
                meta_p.write_bytes(_get(url + "meta.json", binaire=True))
            except Exception:
                pass
        print("   installée.")
    except Exception as e:
        print(f"(mise à jour impossible pour l'instant : {e})")


def main():
    os.chdir(BASE)
    print(f"AUTOPSIE — lanceur v{__version__}")
    args = sys.argv[1:]
    mettre_a_jour()

    if "--maj-seulement" in args:
        print(f"Version en place : v{version_locale() or 'inconnue'}")
        return

    if not CERVEAU.exists():
        print("autopsie.py est introuvable à côté du lanceur, et update.json "
              "ne pointe vers aucune source.\nPlace autopsie.py dans ce "
              "dossier, ou renseigne l'URL dans update.json.")
        return

    # « lance tout » : le coach ouvre lui-même la fenêtre de l'appli.
    # (Avant la 1.3, on ouvrait ici un onglet sur le vieux fichier HTML
    # statique — c'est fini : une seule fenêtre, toujours à jour.)
    if not args:
        args = ["--coach"]

    sys.argv = ["autopsie.py"] + args
    runpy.run_path(str(CERVEAU), run_name="__main__")


if __name__ == "__main__":
    code_sortie = 0
    try:
        main()
    except KeyboardInterrupt:
        pass
    except SystemExit as e:
        code_sortie = e.code if isinstance(e.code, int) else 1
    except Exception:
        import traceback
        traceback.print_exc()
        code_sortie = 1
    if code_sortie:
        try:
            input("\nAppuie sur Entrée pour fermer…")
        except Exception:
            pass
    sys.exit(code_sortie)
