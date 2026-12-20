#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AUTOPSIE V0 — ton op.gg personnel, avec le coach intégré.
Suit chacune de tes parties classées via l'API officielle Riot,
les stocke en local (SQLite), et génère un tableau de bord HTML :
protocole, forme, horaires, heatmap de tes morts, cap de fin de saison.

Zéro dépendance : Python 3.9+ uniquement (bibliothèque standard).

Usage :
    python autopsie.py              # synchronise + régénère autopsie.html
    python autopsie.py --open      # pareil, puis ouvre le dashboard
    python autopsie.py --coach     # MODE COACH : ping "c'est l'heure de jouer",
                                   # stop-loss (2 défaites de suite), quota du
                                   # jour, et assistant champ select (lecture
                                   # du client LoL : tes matchups personnels)
    python autopsie.py --deep 300  # remonte ~300 parties d'historique pour
                                   # fiabiliser les matchups (sans timelines)
    python autopsie.py --watch 10  # resynchronise toutes les 10 minutes
    python autopsie.py --demo      # dashboards de démonstration (sans clé API)
    python autopsie.py --games 60  # profondeur de l'historique à vérifier
    python autopsie.py --reset-key # redonner une clé API (elles expirent en 24 h)
    python autopsie.py --objectif  # refaire l'entretien : l'appli se reconstruit
    python autopsie.py --dossier   # écrit dossier-coach.md : colle-le à Claude
                                   # pour un verdict rédigé sur TA session
"""

__version__ = "1.17.2"

import base64
import html
import json
import random
import sqlite3
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, date, timedelta
from pathlib import Path

# ----------------------------------------------------------------------------
# Réglages du protocole (édite librement : c'est TON coach)
# ----------------------------------------------------------------------------
BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / "config.json"
DB_PATH = BASE / "autopsie.db"

# Le protocole se calibre TOUT SEUL sur les données du joueur :
#   - pool : détecté depuis ses champions les plus joués (modifiable via
#     "pool" et "pool_situationnels" dans config.json pour forcer la main) ;
#   - cibles : par rôle principal et par rang (tables ci-dessous) ;
#   - campagne : baseline = rang à la 1re synchro, record = meilleur rang vu.
SESSION_MAX = 4            # parties max conseillées par session (un bloc)
FIN_DE_SAISON = date(2027, 1, 6)

# LE RUSH DE FIN DE SAISON — objectif par défaut : le palier au-dessus du rang
# actuel (Émeraude -> Diamant, Diamant -> Master…). Tout est forçable dans
# config.json, clé "rush" :
#   "rush": {"actif": true, "objectif": "DIAMOND", "fin": "2027-01-06",
#            "budget_semaine": 6, "budget_weekend": 10, "couvre_feu": "20:30",
#            "mot_d_ordre": "Jinx > Tristana · Vayne si 2 tanks"}
RUSH_DEFAUT = {"actif": True, "type": "palier", "objectif": "",
               "fin": "2027-01-06",
               "budget_semaine": 6, "budget_weekend": 10,
               "couvre_feu": "20:30", "mot_d_ordre": "",
               "fenetres_semaine": "bloc principal 17h-19h30 (3-4 parties) "
                                   "· option 14h30-16h (2 parties)",
               "fenetres_weekend": "trois blocs : 11h · 15h · 17h30 "
                                   "(3-4 parties chacun, jamais enchaînés)"}


def rush_cfg() -> dict:
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        cfg = {}
    r = dict(RUSH_DEFAUT)
    r.update(cfg.get("rush", {}) or {})
    return r

CIBLES_DEFAUT = {"deaths": 5.0, "cs_min": 7.3, "kp": 55.0}
CS_PAR_TIER = {"IRON": 5.0, "BRONZE": 5.3, "SILVER": 5.7, "GOLD": 6.2,
               "PLATINUM": 6.8, "EMERALD": 7.3, "DIAMOND": 8.0,
               "MASTER": 8.5, "GRANDMASTER": 8.5, "CHALLENGER": 8.5}
ROLES_FR = {"BOTTOM": "ADC", "MIDDLE": "mid", "TOP": "top",
            "JUNGLE": "jungle", "UTILITY": "support"}


def cibles_pour(role, tier):
    """Cibles réalistes selon le rôle principal et le rang."""
    cs = CS_PAR_TIER.get(tier or "EMERALD", 7.0)
    if role == "JUNGLE":
        return {"deaths": 5.5, "cs_min": round(cs - 0.8, 1), "kp": 58.0}
    if role == "UTILITY":
        return {"deaths": 6.0, "cs_min": None, "kp": 60.0}
    if role == "TOP":
        return {"deaths": 5.5, "cs_min": cs, "kp": 45.0}
    if role == "MIDDLE":
        return {"deaths": 5.0, "cs_min": cs, "kp": 55.0}
    return {"deaths": 5.0, "cs_min": cs, "kp": 55.0}      # BOTTOM / défaut

ROUTING = "europe"      # match-v5 / account-v1
PLATFORM = "euw1"       # league-v4
QUEUE_SOLO = 420
RATE_SLEEP = 1.3        # secondes entre requêtes (clé dev : 100 req / 2 min)

TIERS = ["IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD",
         "DIAMOND", "MASTER", "GRANDMASTER", "CHALLENGER"]
DIVS = {"IV": 0, "III": 100, "II": 200, "I": 300}
TIERS_FR = {"IRON": "Fer", "BRONZE": "Bronze", "SILVER": "Argent",
            "GOLD": "Gold", "PLATINUM": "Platine", "EMERALD": "Émeraude",
            "DIAMOND": "Diamant", "MASTER": "Master",
            "GRANDMASTER": "Grand Maître", "CHALLENGER": "Challenger"}
DIVS_FR = {"IV": "4", "III": "3", "II": "2", "I": "1"}
RANG_COULEURS = {"IRON": "#8a8a93", "BRONZE": "#b08d6e", "SILVER": "#a8b7bd",
                 "GOLD": "#e3b64f", "PLATINUM": "#4fd1c5",
                 "EMERALD": "#2fd18b", "DIAMOND": "#6ea8ff",
                 "MASTER": "#c084fc", "GRANDMASTER": "#ff6b6b",
                 "CHALLENGER": "#ffd166"}


def couleur_rang(tier):
    return RANG_COULEURS.get(tier, "#8b7bff")


class ApiKeyError(Exception):
    pass


# ----------------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------------
def load_config(reset_key: bool = False) -> dict:
    cfg = {}
    if CONFIG_PATH.exists():
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    besoin_id = "riot_id" not in cfg
    besoin_cle = reset_key or not cfg.get("api_key")
    besoin_plan = "objectif" not in cfg
    if besoin_id or besoin_cle or besoin_plan:
        fait = False
        try:
            fait = accueil_web(cfg, besoin_id, besoin_cle, besoin_plan)
        except Exception as e:
            print(f"(accueil navigateur indisponible : {e})")
        if not fait:                      # repli console
            if besoin_id:
                print("— Première configuration —")
                rid = ""
                while "#" not in rid:
                    rid = input("Riot ID (Nom#TAG, ex. LaPeace#EUW) : ").strip()
                    if "#" not in rid:
                        print("   Il manque le #TAG (visible dans le client, "
                              "sous ton nom).")
                cfg["riot_id"], cfg["tag_line"] = rid.split("#", 1)
            if besoin_cle:
                print("Clé API Riot — gratuite sur https://developer.riotgames.com")
                print("   Conseil : demande la « PERSONAL API KEY » (Register")
                print("   Product → Personal API Key) : elle n'expire JAMAIS.")
                cfg["api_key"] = (input("Clé (RGAPI-…) : ")
                                  .strip().strip('"').strip("'"))
    cfg.setdefault("count", 40)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    return cfg


def accueil_web(cfg, besoin_id=True, besoin_cle=True, besoin_plan=True):
    """L'accueil DANS l'appli : une page locale aux couleurs d'Autopsie
    s'ouvre dans le navigateur, le joueur remplit, tout s'enchaîne.
    Rend True si le formulaire a été soumis, False -> repli console."""
    import http.server
    import socketserver

    def sec(visible, html):
        return html if visible else ""

    opts = "".join(
        f"<option value='{t}'>{TIERS_FR[t]}</option>"
        for t in TIERS[:9] if t != "IRON")
    bloc_id = sec(besoin_id, """
  <label>Ton Riot ID <span class='n'>(Nom#TAG — visible dans le client)</span>
    <input name='riot' placeholder='Diddy BodyGuard#OIL' required
           pattern='[^#]+#.+'>
  </label>""")
    bloc_cle = sec(besoin_cle, """
  <label>Ta clé API Riot
    <input name='cle' placeholder='RGAPI-…' required autocomplete='off'>
  </label>
  <p class='n'>Gratuite sur <a href='https://developer.riotgames.com'
  target='_blank'>developer.riotgames.com</a> — le bon réflexe :
  <b>Register Product → Personal API Key</b>, elle n'expire jamais
  (la clé de développement meurt toutes les 24 h).</p>""")
    bloc_plan = sec(besoin_plan, """
  <p class='titre2'>Ta campagne</p>
  <label>Ton objectif réel, dans tes mots <span class='n'>(il guide ton
  dossier d'arrivée — ex. : « atteindre Diamant avant la fin de la
  saison », « remonter Platine en jouant propre »)</span>
    <input name='objreel' placeholder='Dis-le comme tu le penses'>
  </label>
  <label class='radio'><input type='radio' name='plan' value='standard'
    checked onchange="perso.style.display='none'">
    <b>Plan standard</b> — viser le palier au-dessus · 6 parties/j en
    semaine, 10 le week-end · couvre-feu 20:30</label>
  <label class='radio'><input type='radio' name='plan' value='perso'
    onchange="perso.style.display='block'">
    <b>Personnaliser</b></label>
  <div id='perso' style='display:none'>
    <label>Objectif
      <select name='objtype'>
        <option value='1'>Atteindre un palier</option>
        <option value='2'>Battre mon record de la saison</option>
        <option value='3'>Discipline (sans course aux LP)</option>
      </select></label>
    <label>Palier visé <span class='n'>(si « atteindre un palier »)</span>
      <select name='palier'><option value=''>Le palier au-dessus de mon
      rang</option>__OPTS__</select></label>
    <label>Date limite <input type='date' name='fin' value='__FIN__'></label>
    <div class='deux'>
      <label>Parties max / jour de semaine
        <input type='number' name='bs' value='6' min='1' max='30'></label>
      <label>Parties max / jour de week-end
        <input type='number' name='bw' value='10' min='1' max='30'></label>
    </div>
    <label>Couvre-feu <input type='time' name='cf' value='20:30'></label>
    <label>Mot d'ordre <span class='n'>(affiché en tête, optionnel)</span>
      <input name='mot' placeholder='Jinx > Karthus · zéro découverte'></label>
  </div>""").replace("__OPTS__", opts).replace("__FIN__", str(FIN_DE_SAISON))

    PAGE = ("""<!doctype html><html lang='fr'><head><meta charset='utf-8'>
<meta name='viewport' content='width=device-width, initial-scale=1'>
<title>Bienvenue — Autopsie</title><style>
@import url('https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=Inter:wght@400;600&display=swap');
:root{--abyss:#131322;--panel:#1a1a2e;--line:#2b2b4a;--bone:#f0eef8;
--fog:#8d8aa8;--gold:#8b7bff;--teal:#3ddfa8}
*{box-sizing:border-box}
body{margin:0;background:var(--abyss);color:var(--bone);
font:15px/1.6 Inter,system-ui,sans-serif;padding:34px 18px 60px}
main{max-width:560px;margin:0 auto}
h1{font-family:'Space Grotesk',system-ui;font-weight:700;font-size:30px;
margin:0 0 4px;letter-spacing:.04em}
h1 b{color:var(--gold)}
.sous{color:var(--fog);margin:0 0 22px}
form{background:var(--panel);border:1px solid var(--line);
border-radius:14px;padding:22px}
label{display:block;margin:0 0 14px;font-weight:600;font-size:13.5px}
input,select{display:block;width:100%;margin-top:6px;padding:11px 13px;
background:#131322;border:1px solid var(--line);border-radius:9px;
color:var(--bone);font:14px 'JetBrains Mono',Inter,monospace}
input:focus,select:focus{outline:2px solid var(--gold);border-color:var(--gold)}
.n{color:var(--fog);font-weight:400;font-size:12.5px}
p.n{margin:-6px 0 16px;line-height:1.55}
a{color:var(--gold)}
.titre2{font:700 11px 'Space Grotesk',system-ui;text-transform:uppercase;
letter-spacing:.2em;color:var(--fog);margin:22px 0 10px}
.radio{font-weight:400;display:flex;gap:10px;align-items:flex-start;
background:#131322;border:1px solid var(--line);border-radius:9px;
padding:11px 13px;cursor:pointer}
.radio input{width:auto;margin:3px 0 0}
.deux{display:grid;grid-template-columns:1fr 1fr;gap:12px}
button{width:100%;margin-top:8px;padding:14px;border:none;border-radius:10px;
background:var(--gold);color:#12101f;font:700 16px 'Space Grotesk',system-ui;
cursor:pointer;letter-spacing:.03em}
button:hover{filter:brightness(1.1)}
</style></head><body><main>
<h1>AUTOPSIE<b>.</b></h1>
<p class='sous'>Ton coach de campagne. Trente secondes et on ne se quitte plus.</p>
<form method='POST' action='/'>"""
            + bloc_id + bloc_cle + bloc_plan +
            """<button type='submit'>C'est parti 🏁</button>
</form>
<p class='n' style='margin-top:14px'>Tout reste sur ton PC : la clé ne vit
que dans config.json, à côté de l'exe.</p>
</main></body></html>""")

    MERCI = """<!doctype html><html lang='fr'><head><meta charset='utf-8'>
<title>Autopsie — c'est noté</title><style>
body{margin:0;background:#131322;color:#f0eef8;display:grid;
place-items:center;height:100vh;font:17px/1.7 system-ui;text-align:center}
b{color:#8b7bff}</style></head><body><div>
<p style='font-size:42px;margin:0'>🏁</p>
<p><b>C'est noté.</b> L'installation continue toute seule —<br>
la première fois, je remonte ton historique (6-8 min),<br>
puis ton dashboard s'ouvrira ici même.</p>
<p style='color:#8d8aa8;font-size:13.5px'>Tu peux fermer cet onglet.</p>
</div></body></html>"""

    reponses, fini = {}, {"ok": False}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(PAGE.encode("utf-8"))

        def do_POST(self):
            lg = int(self.headers.get("Content-Length", 0))
            brut = self.rfile.read(lg).decode("utf-8")
            for k, v in urllib.parse.parse_qs(brut).items():
                reponses[k] = v[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(MERCI.encode("utf-8"))
            fini["ok"] = True

        def log_message(self, *a):
            pass

    socketserver.TCPServer.allow_reuse_address = True
    srv = socketserver.TCPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    srv.timeout = 1
    print(f"Accueil Autopsie ouvert "
          f"(http://127.0.0.1:{port}) — je t'attends…")
    ouvrir_fenetre_app(f"http://127.0.0.1:{port}/")
    try:
        for _ in range(600):                 # 10 minutes max
            srv.handle_request()
            if fini["ok"]:
                break
    finally:
        srv.server_close()
    if not fini["ok"]:
        return False

    if besoin_id and "#" in reponses.get("riot", ""):
        _rid, _tag = reponses["riot"].strip().split("#", 1)
        cfg["riot_id"] = _rid.strip()
        cfg["tag_line"] = _tag.strip().lstrip("#").strip()
    if besoin_cle and reponses.get("cle"):
        cfg["api_key"] = reponses["cle"].strip().strip('"').strip("'")
    if besoin_plan:
        if reponses.get("plan", "standard") == "perso":
            typ = {"1": "palier", "2": "record",
                   "3": "discipline"}.get(reponses.get("objtype", "1"),
                                          "palier")
            palier = reponses.get("palier", "")
            palier = palier if palier in TIERS else ""
            fin = reponses.get("fin", "") or str(FIN_DE_SAISON)
            try:
                date.fromisoformat(fin)
            except ValueError:
                fin = str(FIN_DE_SAISON)

            def _n(cle_, defaut):
                try:
                    return max(1, int(reponses.get(cle_, "")))
                except ValueError:
                    return defaut
            bs, bw = _n("bs", 6), _n("bw", 10)
            cf = reponses.get("cf", "20:30") or "20:30"
            mot = reponses.get("mot", "").strip()
        else:
            typ, palier, fin = "palier", "", str(FIN_DE_SAISON)
            bs, bw, cf, mot = 6, 10, "", ""   # couvre-feu : calculé
        objr = reponses.get("objreel", "").strip()
        if objr:
            cfg["objectif_reel"] = objr
            bas_ = objr.lower()
            if not palier:
                for cle_, t_ in PALIERS_SAISIE.items():
                    if cle_ in bas_:
                        palier = t_
                        break
            if not mot:
                mot = objr[:90]
        cfg["objectif"] = {"type": typ}
        cfg["rush"] = {"actif": typ != "discipline", "type": typ,
                       "objectif": palier, "fin": fin,
                       "budget_semaine": bs, "budget_weekend": bw,
                       "couvre_feu": cf, "mot_d_ordre": mot,
                       "fenetres_semaine": RUSH_DEFAUT["fenetres_semaine"],
                       "fenetres_weekend": RUSH_DEFAUT["fenetres_weekend"]}
    print("Accueil terminé — c'est noté.")
    return True


PALIERS_SAISIE = {
    "fer": "IRON", "iron": "IRON", "bronze": "BRONZE", "argent": "SILVER",
    "silver": "SILVER", "or": "GOLD", "gold": "GOLD", "platine": "PLATINUM",
    "plat": "PLATINUM", "emeraude": "EMERALD", "émeraude": "EMERALD",
    "diamant": "DIAMOND", "diamond": "DIAMOND", "master": "MASTER",
    "gm": "GRANDMASTER", "grand maitre": "GRANDMASTER",
    "grand maître": "GRANDMASTER", "challenger": "CHALLENGER",
    "chall": "CHALLENGER"}


def entretien(cfg, force=False):
    """L'entretien du coach : décris ta campagne, l'appli se construit
    autour. Relançable à tout moment : python autopsie.py --objectif"""
    if cfg.get("objectif") and not force:
        return cfg
    print("\n— L'entretien du coach —")
    express = False
    if not force:
        rep = input("ENTRÉE = plan standard (viser le palier au-dessus · "
                    "6 parties/j en semaine, 10 le week-end · couvre-feu "
                    "20:30)  ·  P = personnaliser : ").strip().lower()
        express = rep != "p"
    if express:
        typ, palier, fin = "palier", "", str(FIN_DE_SAISON)
        bs, bw, cf, mot = 6, 10, "20:30", ""
        print("Plan standard noté — modifiable quand tu veux : --objectif")
    else:
        print("Trente secondes : dis-moi ta campagne, je me construis autour.")
        print("  1. Atteindre un palier (course aux LP, plan chiffré jour par jour)")
        print("  2. Battre ton record de la saison")
        print("  3. Discipline : progresser proprement, sans course aux LP")
        choix = input("Ton objectif [1] : ").strip() or "1"
        typ = {"1": "palier", "2": "record",
               "3": "discipline"}.get(choix, "palier")
        palier = ""
        if typ == "palier":
            saisie = input("Quel palier ? (ex. diamant — Entrée = le palier "
                           "au-dessus de ton rang) : ").strip().lower()
            palier = PALIERS_SAISIE.get(saisie, "")
            if saisie and not palier:
                print("   (pas reconnu — je viserai le palier au-dessus "
                      "de ton rang)")
        fin = ""
        if typ != "discipline":
            fin = input(f"Date limite ? (AAAA-MM-JJ — Entrée = fin de "
                        f"saison, {FIN_DE_SAISON}) : ").strip()
            try:
                date.fromisoformat(fin)
            except ValueError:
                fin = str(FIN_DE_SAISON)

        def _nombre(txt, defaut):
            try:
                return max(1, int(input(txt).strip()))
            except ValueError:
                return defaut
        bs = _nombre("Parties max, un jour de semaine ? [6] : ", 6)
        bw = _nombre("Parties max, un jour de week-end ? [10] : ", 10)
        cf = (input("Couvre-feu — après, on ne lance plus ? [20:30] : ")
              .strip() or "20:30")
        mot = input("Un mot d'ordre, affiché en tête ? (Entrée = aucun) : "
                    ).strip()
    cfg["objectif"] = {"type": typ}
    cfg["rush"] = {"actif": typ != "discipline", "type": typ,
                   "objectif": palier, "fin": fin or str(FIN_DE_SAISON),
                   "budget_semaine": bs, "budget_weekend": bw,
                   "couvre_feu": cf, "mot_d_ordre": mot,
                   "fenetres_semaine": RUSH_DEFAUT["fenetres_semaine"],
                   "fenetres_weekend": RUSH_DEFAUT["fenetres_weekend"]}
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False),
                           encoding="utf-8")
    print("C'est noté. Après la synchro, ton briefing et ton plan chiffré "
          "t'attendent en tête du dashboard.\n")
    return cfg


# ----------------------------------------------------------------------------
# Accès API Riot (bibliothèque standard, limite de débit respectée)
# ----------------------------------------------------------------------------
def riot_get(url: str, key: str):
    time.sleep(RATE_SLEEP)
    req = urllib.request.Request(url, headers={
        "X-Riot-Token": (key or "").strip().strip('"').strip("'"),
        "User-Agent": "Autopsie/1.3 (coach perso; "
                      "+https://github.com/Kazza2115/autopsie)",
        "Accept": "application/json",
        "Accept-Language": "fr-CH,fr;q=0.9",
    })
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = int(e.headers.get("Retry-After", "10"))
                print(f"   … limite de débit, pause {wait}s")
                time.sleep(wait + 1)
                continue
            if e.code == 400:
                raise ApiKeyError(
                    "Riot a répondu 400 (requête invalide). En général : "
                    "pseudo ou clé abîmés — espaces, guillemets, ou le "
                    "#TAG collé dans le mauvais champ. Ouvre ⚙ Réglages "
                    "et vérifie les champs Joueur et Clés."
                )
            if e.code in (401, 403):
                raise ApiKeyError(
                    f"Riot a refusé la clé ({e.code}). Regénère-la sur "
                    f"developer.riotgames.com et colle-la dans ⚙ "
                    f"Réglages (sans espaces ni guillemets). Une "
                    f"Personal Key toute neuve peut attendre encore "
                    f"l'approbation Riot — prends la clé de dev du "
                    f"tableau de bord en attendant."
                )
            if e.code == 404:
                return None
            raise
        except urllib.error.URLError as e:
            if attempt == 3:
                raise
            print(f"   … réseau instable ({e.reason}), nouvel essai")
            time.sleep(3)
    return None


# ----------------------------------------------------------------------------
# Base de données
# ----------------------------------------------------------------------------
def db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS matches(
        match_id TEXT PRIMARY KEY, ts INTEGER, duration INTEGER,
        champion TEXT, win INTEGER, kills INTEGER, deaths INTEGER,
        assists INTEGER, cs INTEGER, cs_min REAL, kp REAL,
        position TEXT, remake INTEGER, protocol TEXT, queue INTEGER,
        opp_adc TEXT, opp_supp TEXT)""")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(matches)")}
    for col in ("opp_adc", "opp_supp"):
        if col not in cols:                      # migration depuis la V0
            conn.execute(f"ALTER TABLE matches ADD COLUMN {col} TEXT")
    conn.execute("""CREATE TABLE IF NOT EXISTS deaths(
        match_id TEXT, ts_s INTEGER, x INTEGER, y INTEGER, killer TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS allies(
        match_id TEXT, puuid TEXT, riot_id TEXT, champion TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS meta(
        key TEXT PRIMARY KEY, value TEXT)""")
    return conn


def meta_set(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, json.dumps(value)))
    conn.commit()


def meta_get(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


# ----------------------------------------------------------------------------
# Logique coach
# ----------------------------------------------------------------------------
def role_principal(rows):
    """Rôle le plus joué sur les ~40 dernières parties."""
    freq = {}
    for r in rows[-40:]:
        p = r.get("position") or ""
        if p:
            freq[p] = freq.get(p, 0) + 1
    return max(freq, key=freq.get) if freq else "BOTTOM"


def pool_auto(rows):
    """Détecte le pool du joueur depuis ses données.
    Forçable via config.json : "pool": [...], "pool_situationnels": [...]."""
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        cfg = {}
    if cfg.get("pool"):
        return {"tit": set(cfg["pool"]),
                "situ": set(cfg.get("pool_situationnels", []))}
    recents = rows[-120:]
    stats = {}
    for r in recents:
        n, w = stats.get(r["champion"], (0, 0))
        stats[r["champion"]] = (n + 1, w + r["win"])
    classement = sorted(stats.items(), key=lambda kv: -kv[1][0])
    seuil_tit = max(4, len(recents) // 12)
    seuil_situ = max(3, len(recents) // 15)
    tit = {c for c, (n, w) in classement[:3] if n >= seuil_tit}
    # Piliers de carrière : un champion très joué sur TOUTE la base, encore
    # présent dans les 40 dernières parties, reste titulaire même si les
    # dernières semaines étaient à l'expérimentation. Sans ça, une phase
    # Karthus/Annie suffit à faire déclarer la Jinx "hors pool" — absurde.
    carriere = {}
    for r in rows:
        n, w = carriere.get(r["champion"], (0, 0))
        carriere[r["champion"]] = (n + 1, w + r["win"])
    presents = {r["champion"] for r in rows[-40:]}
    for c, (n, w) in carriere.items():
        if n >= 20 and 100 * w / n >= 48 and c in presents:
            tit.add(c)
    if len(tit) > 4:
        tit = set(sorted(tit, key=lambda c: -carriere[c][0])[:4])
    situ = [c for c, (n, w) in classement
            if c not in tit and n >= seuil_situ and 100 * w / n >= 52]
    return {"tit": tit, "situ": set(situ[:2])}


def classer(champion, position, pool, role):
    """Statut d'une partie vis-à-vis du protocole auto-calibré."""
    if position and position != role:
        return "autofill"
    if champion in pool["tit"]:
        return "ok"
    if champion in pool["situ"]:
        return "situ"
    return "off"


def abs_lp(tier: str, rank: str, lp: int):
    if tier not in TIERS:
        return None
    base = TIERS.index(tier) * 400
    return base + DIVS.get(rank, 0) + lp if tier in TIERS[:7] else base + lp


# ----------------------------------------------------------------------------
# Synchronisation
# ----------------------------------------------------------------------------
def sync(conn: sqlite3.Connection, cfg: dict, verbose: bool = True):
    key = cfg["api_key"]
    name_q = urllib.parse.quote(cfg["riot_id"])
    tag_q = urllib.parse.quote(cfg["tag_line"])

    # Verrou anti-mélange : chaque base appartient à UN compte, point.
    # Mais avant de refuser, le puuid tranche : si la base contient bien
    # les données du compte actuel sous une vieille étiquette (séquelle
    # du bug 1.5.x), on répare au lieu de bloquer.
    actuel = f"{cfg.get('riot_id', '')}#{cfg.get('tag_line', '')}"
    proprietaire = meta_get(conn, "riot_id")
    if proprietaire and proprietaire.lower() != actuel.lower():
        p_loc = meta_get(conn, "puuid")
        acc_v = riot_get(f"https://{ROUTING}.api.riotgames.com/riot/"
                         f"account/v1/accounts/by-riot-id/{name_q}/{tag_q}",
                         key) or {}
        if p_loc and acc_v.get("puuid") == p_loc:
            meta_set(conn, "riot_id", actuel)
            proprietaire = actuel
            print(f"   Étiquette de la base corrigée → {actuel} "
                  f"(les données étaient bien les siennes).")
        else:
            raise RuntimeError(
                f"cette base appartient à {proprietaire} — je refuse d'y "
                f"mélanger les parties de {actuel}. Ouvre le client LoL "
                f"sur le bon compte et relance : l'appli suit le compte "
                f"connecté.")
    if not proprietaire:
        meta_set(conn, "riot_id", actuel)

    def _resoudre_puuid():
        acc = riot_get(f"https://{ROUTING}.api.riotgames.com/riot/account/"
                       f"v1/accounts/by-riot-id/{name_q}/{tag_q}", key)
        if not acc:
            raise ApiKeyError(
                f"Je ne trouve pas « {cfg.get('riot_id', '?')}#"
                f"{cfg.get('tag_line', '?')} » côté Riot (EUW). Vérifie "
                f"le pseudo dans ⚙ Réglages, champ Joueur : le nom sans "
                f"le #, le tag à côté (ou le compte a été renommé).")
        meta_set(conn, "puuid", acc["puuid"])
        return acc["puuid"]

    puuid = meta_get(conn, "puuid")
    if not puuid:
        puuid = _resoudre_puuid()
        print(f"Compte lié : {cfg['riot_id']}#{cfg['tag_line']}")

    # Rang actuel (SoloQ). Les puuid sont CHIFFRÉS PAR CLÉ chez Riot :
    # après un changement de clé, le puuid stocké devient illisible et
    # Riot répond 400 — dans ce cas on le re-dérive avec la clé actuelle
    # et on repart, tout seul.
    url_rang = (f"https://{PLATFORM}.api.riotgames.com/lol/league/v4/"
                f"entries/by-puuid/{{}}")
    try:
        entries = riot_get(url_rang.format(puuid), key) or []
    except ApiKeyError as e:
        if "400" not in str(e):
            raise
        puuid = _resoudre_puuid()
        print("   (nouvelle clé détectée — identifiant re-dérivé, "
              "rien à faire de ton côté)")
        entries = riot_get(url_rang.format(puuid), key) or []
    solo = next((e for e in entries if e.get("queueType") == "RANKED_SOLO_5x5"), None)
    if solo:
        meta_set(conn, "rank", solo)
        cur = abs_lp(solo.get("tier", ""), solo.get("rank", ""),
                     solo.get("leaguePoints", 0))
        if cur is not None:
            txt = (f"{TIERS_FR.get(solo['tier'], solo['tier'])} "
                   f"{DIVS_FR.get(solo.get('rank', ''), '')} · "
                   f"{solo.get('leaguePoints', 0)} LP")
            if not meta_get(conn, "baseline"):
                meta_set(conn, "baseline",
                         {"abs": cur, "txt": txt,
                          "date": date.today().strftime("%d %b")})
            peak = meta_get(conn, "peak") or {"abs": -1}
            if cur >= peak["abs"]:
                meta_set(conn, "peak", {"abs": cur, "txt": txt})
            if rush_cfg().get("actif") and not meta_get(conn, "rush_depart"):
                meta_set(conn, "rush_depart",
                         {"abs": cur, "txt": txt,
                          "date": date.today().isoformat()})
            jmap = meta_get(conn, "abs_par_jour") or {}
            jmap[str(date.today())] = cur
            for k in sorted(jmap)[:-60]:        # on garde ~2 mois
                del jmap[k]
            meta_set(conn, "abs_par_jour", jmap)

    # Parties à récupérer
    ids = riot_get(f"https://{ROUTING}.api.riotgames.com/lol/match/v5/matches/"
                   f"by-puuid/{puuid}/ids?queue={QUEUE_SOLO}&start=0&count={cfg['count']}",
                   key) or []
    known = {r[0] for r in conn.execute("SELECT match_id FROM matches")}
    todo = [m for m in ids if m not in known]
    if not todo:
        if verbose:
            print("Aucune nouvelle partie classée.")
    else:
        print(f"{len(todo)} nouvelle(s) partie(s) à autopsier…")

    for i, mid in enumerate(reversed(todo), 1):          # anciennes d'abord
        m = riot_get(f"https://{ROUTING}.api.riotgames.com/lol/match/v5/matches/{mid}", key)
        if not m:
            continue
        info = m["info"]
        me = next(p for p in info["participants"] if p["puuid"] == puuid)
        dur = info.get("gameDuration", 0)
        team_kills = sum(p["kills"] for p in info["participants"]
                         if p["teamId"] == me["teamId"]) or 1
        cs = me.get("totalMinionsKilled", 0) + me.get("neutralMinionsKilled", 0)
        pos = me.get("teamPosition") or me.get("individualPosition") or ""

        def _opp(role):
            return next((p["championName"] for p in info["participants"]
                         if p["teamId"] != me["teamId"]
                         and (p.get("teamPosition") or p.get("individualPosition")) == role),
                        None)
        row = dict(
            match_id=mid, ts=info["gameStartTimestamp"], duration=dur,
            champion=me["championName"], win=int(me["win"]),
            kills=me["kills"], deaths=me["deaths"], assists=me["assists"],
            cs=cs, cs_min=round(cs / max(dur / 60, 1), 2),
            kp=round(100 * (me["kills"] + me["assists"]) / team_kills, 1),
            position=pos, remake=int(dur < 300),
            protocol="",
            queue=info.get("queueId", QUEUE_SOLO),
            opp_adc=_opp(pos or "BOTTOM"), opp_supp=_opp("UTILITY"),
        )
        conn.execute("INSERT OR REPLACE INTO matches VALUES("
                     ":match_id,:ts,:duration,:champion,:win,:kills,:deaths,"
                     ":assists,:cs,:cs_min,:kp,:position,:remake,:protocol,:queue,"
                     ":opp_adc,:opp_supp)", row)
        conn.execute("DELETE FROM allies WHERE match_id=?", (mid,))
        for p in info["participants"]:
            if p["teamId"] == me["teamId"] and p["puuid"] != puuid:
                g = p.get("riotIdGameName") or p.get("summonerName") or "?"
                t = p.get("riotIdTagline") or ""
                conn.execute("INSERT INTO allies VALUES(?,?,?,?)",
                             (mid, p["puuid"], f"{g}#{t}" if t else g,
                              p["championName"]))

        # Timeline : chaque mort avec sa position sur la carte
        if not row["remake"]:
            tl = riot_get(f"https://{ROUTING}.api.riotgames.com/lol/match/v5/"
                          f"matches/{mid}/timeline", key)
            if tl:
                pid = me["participantId"]
                champs = {p["participantId"]: p["championName"]
                          for p in info["participants"]}
                conn.execute("DELETE FROM deaths WHERE match_id=?", (mid,))
                for frame in tl["info"]["frames"]:
                    for ev in frame.get("events", []):
                        if ev.get("type") == "CHAMPION_KILL" and ev.get("victimId") == pid:
                            p = ev.get("position", {})
                            conn.execute(
                                "INSERT INTO deaths VALUES(?,?,?,?,?)",
                                (mid, ev["timestamp"] // 1000,
                                 p.get("x", 0), p.get("y", 0),
                                 champs.get(ev.get("killerId"), "?")))
        conn.commit()
        print(f"   [{i}/{len(todo)}] {row['champion']:<10} "
              f"{'V' if row['win'] else 'D'}  {row['kills']}/{row['deaths']}/{row['assists']}")

    meta_set(conn, "last_sync", datetime.now().strftime("%d.%m.%Y %H:%M"))


# ----------------------------------------------------------------------------
# Agrégats
# ----------------------------------------------------------------------------
def fetch_rows(conn):
    cur = conn.execute("""SELECT match_id, ts, duration, champion, win, kills,
        deaths, assists, cs, cs_min, kp, position, remake, protocol,
        opp_adc, opp_supp
        FROM matches WHERE remake=0 AND (queue IS NULL OR queue=420)
        ORDER BY ts""")
    cols = [c[0] for c in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    for r in rows:
        dt = datetime.fromtimestamp(r["ts"] / 1000)
        r["dt"], r["hour"], r["day"] = dt, dt.hour, dt.date()
    return rows


def fetch_deaths(conn):
    return conn.execute("""SELECT d.x, d.y, d.ts_s, d.killer, m.champion, m.ts
        FROM deaths d JOIN matches m ON m.match_id=d.match_id
        WHERE m.remake=0 AND d.x>0""").fetchall()


def moyenne(rows, field):
    return round(sum(r[field] for r in rows) / len(rows), 2) if rows else None


def aggregats(rows):
    recent = rows[-20:]
    agg = {
        "n": len(rows),
        "wr": round(100 * sum(r["win"] for r in rows) / len(rows)) if rows else 0,
        "r20_wr": round(100 * sum(r["win"] for r in recent) / len(recent)) if recent else 0,
        "r20_deaths": moyenne(recent, "deaths"),
        "r20_cs": moyenne(recent, "cs_min"),
        "r20_kp": moyenne(recent, "kp"),
    }
    heures = {}
    for r in rows:
        heures.setdefault(r["hour"], []).append(r["win"])
    agg["heures"] = sorted(
        (h, round(100 * sum(w) / len(w)), len(w))
        for h, w in heures.items() if len(w) >= 2)
    champs = {}
    for r in rows:
        champs.setdefault(r["champion"], []).append(r)
    agg["champs"] = sorted(
        ((c, len(g), round(100 * sum(x["win"] for x in g) / len(g)),
          moyenne(g, "deaths"), moyenne(g, "cs_min"), moyenne(g, "kp"))
         for c, g in champs.items()),
        key=lambda t: -t[1])
    agg["role"] = role_principal(rows)
    today = date.today()
    agg["jours"] = [(d, sum(1 for r in rows if r["day"] == d))
                    for d in (today - timedelta(days=i) for i in range(9, -1, -1))]
    agg["auj"] = sum(1 for r in rows if r["day"] == today)
    return agg


# ----------------------------------------------------------------------------
# Mode démo (aucune clé requise : données plausibles pour voir le dashboard)
# ----------------------------------------------------------------------------
def demo_rows():
    random.seed(7)
    rows, deaths = [], []
    champs = (["Jinx"] * 7 + ["Tristana"] * 6 + ["Vayne"] * 4 +
              ["Annie"] * 3 + ["Ezreal"] * 1 + ["Leona"] * 1)
    now = datetime.now()
    for i, champ in enumerate(champs):
        dt = now - timedelta(days=random.randint(0, 12),
                             hours=random.choice([0, 1, 2, 3, 4, 5, 6]))
        dt = dt.replace(hour=random.choices(
            [13, 14, 16, 17, 17, 17, 18, 20, 21], k=1)[0], minute=random.randint(0, 59))
        bonus = 0.18 if dt.hour in (16, 17) else (-0.08 if dt.hour >= 20 else 0)
        win = random.random() < 0.52 + bonus
        d = max(0, int(random.gauss(4.6 if win else 6.4, 1.6)))
        k = max(0, int(random.gauss(9 if win else 6, 3)))
        a = max(0, int(random.gauss(7, 3)))
        dur = random.randint(1500, 2200)
        pos = "UTILITY" if champ == "Leona" else "BOTTOM"
        opp = random.choice(["Caitlyn", "Caitlyn", "Caitlyn", "Draven", "Draven",
                             "Ashe", "Ashe", "MissFortune", "Ezreal", "Jhin"])
        if opp == "Draven":
            win = random.random() < 0.25          # ta némésis de démo
        if opp == "Ashe":
            win = random.random() < 0.8
        rows.append(dict(
            match_id=f"DEMO_{i}", ts=int(dt.timestamp() * 1000), duration=dur,
            champion=champ, win=int(win), kills=k, deaths=d, assists=a,
            cs=int(dur / 60 * random.uniform(6.6, 8.6)),
            cs_min=round(random.uniform(6.6, 8.6), 2),
            kp=round(random.uniform(42, 68), 1), position=pos, remake=0,
            protocol="",
            opp_adc=opp, opp_supp=random.choice(["Leona", "Lulu", "Thresh", "Nami"]),
            dt=dt, hour=dt.hour, day=dt.date()))
        for _ in range(d):
            if random.random() < 0.55:          # morts côté bot/river
                x, y = random.randint(7000, 14000), random.randint(1000, 8000)
            else:
                x, y = random.randint(2000, 13000), random.randint(2000, 13000)
            deaths.append((x, y, random.randint(300, dur), "Caitlyn",
                           champ, int(dt.timestamp() * 1000)))
    for j, r in enumerate(rows[7:12]):        # némésis garantie (côté Tristana)
        r["opp_adc"], r["win"] = "Draven", int(j == 0)
    rows.sort(key=lambda r: r["ts"])
    rank = {"tier": "EMERALD", "rank": "IV", "leaguePoints": 38,
            "wins": 375, "losses": 363}
    campagne = {"baseline": {"abs": 2038, "txt": "Émeraude 4 · 38 LP",
                             "date": "14 déc"},
                "peak": {"abs": 2254, "txt": "Émeraude 2 · 54 LP"},
                "rush_depart": {"abs": 2000, "txt": "Émeraude 4 · 0 LP",
                                "date": (date.today()
                                         - timedelta(days=2)).isoformat()},
                "jours_abs": {
                    str(date.today() - timedelta(days=11 - i)): v
                    for i, v in enumerate([1944, 1968, 1950, 1992, 2012,
                                           1988, 2024, 2006, 1982, 2000,
                                           2018, 2038])}}
    return rows, deaths, rank, campagne


# ----------------------------------------------------------------------------
# Rendu HTML (SVG dessinés à la main, zéro dépendance, lisible hors-ligne)
# ----------------------------------------------------------------------------
# D.A. « FACETTES » — low-poly sur indigo profond. Les clés gardent leurs
# noms historiques (gold = accent principal) pour ne rien casser.
C = dict(abyss="#131322", panel="#1a1a2e", line="#2b2b4a", bone="#f0eef8",
         fog="#8d8aa8", gold="#8b7bff", teal="#3ddfa8", blood="#ff5d73",
         dim="#3a3a5c")


SCRIPT_TABS = """<script>
(function() {
  var tabs = document.querySelectorAll('.tabs .tab');
  function montre(v) {
    tabs.forEach(function(t) {
      t.classList.toggle('tab-on', t.dataset.vue === v);
    });
    document.querySelectorAll('.vue').forEach(function(s) {
      s.classList.toggle('vue-on', s.id === 'vue-' + v);
    });
    try { localStorage.setItem('autopsie_vue', v); } catch (e) {}
  }
  tabs.forEach(function(t) {
    t.addEventListener('click', function() { montre(t.dataset.vue); });
  });
  try {
    var sauve = localStorage.getItem('autopsie_vue');
    if (sauve && document.getElementById('vue-' + sauve)) montre(sauve);
  } catch (e) {}
})();
</script>"""


def bande_poly(seed=7, h=96):
    """Le bandeau low-poly : un maillage de triangles généré, déterministe."""
    rng = random.Random(seed)
    W, cols, lgn = 1200, 16, 3
    pts = {}
    for j in range(lgn + 1):
        for i in range(cols + 1):
            x = i * W / cols + (rng.uniform(-20, 20) if 0 < i < cols else 0)
            y = j * h / lgn + (rng.uniform(-13, 13) if 0 < j < lgn else 0)
            pts[(i, j)] = (x, y)
    teintes = [C["gold"], C["gold"], "#6a5bd8", "#4e4290",
               C["teal"], C["blood"]]
    tris = []
    for j in range(lgn):
        for i in range(cols):
            p1, p2 = pts[(i, j)], pts[(i + 1, j)]
            p3, p4 = pts[(i, j + 1)], pts[(i + 1, j + 1)]
            for tri in ((p1, p2, p4), (p1, p4, p3)):
                col = rng.choice(teintes)
                op = rng.uniform(.05, .20)
                pp = " ".join(f"{x:.0f},{y:.0f}" for x, y in tri)
                tris.append(f"<polygon points='{pp}' fill='{col}' "
                            f"opacity='{op:.2f}'/>")
    return (f"<svg class='poly' viewBox='0 0 {W} {h}' "
            f"preserveAspectRatio='none' aria-hidden='true'>"
            f"{''.join(tris)}</svg>")


def svg_tendance_morts(rows, cible_morts=5.0):
    pts = rows[-30:]
    if len(pts) < 2:
        return "<p class='vide'>Pas encore assez de parties.</p>"
    W, H, P = 560, 190, 26
    ymax = max(10, max(r["deaths"] for r in pts) + 1)
    step = (W - 2 * P) / (len(pts) - 1)

    def XY(i, v):
        return P + i * step, H - P - (H - 2 * P) * v / ymax

    grid = "".join(
        f"<line x1='{P}' y1='{XY(0, g)[1]:.0f}' x2='{W - P}' y2='{XY(0, g)[1]:.0f}' "
        f"stroke='{C['line']}' stroke-width='1' opacity='.45'/>"
        f"<text x='{P - 7}' y='{XY(0, g)[1] + 4:.0f}' class='tick' text-anchor='end'>{g}</text>"
        for g in range(0, ymax + 1, 2))
    ty = XY(0, cible_morts)[1]
    cible = (f"<line x1='{P}' y1='{ty:.0f}' x2='{W - P}' y2='{ty:.0f}' "
             f"stroke='{C['gold']}' stroke-width='1.5' stroke-dasharray='6 5'/>"
             f"<text x='{W - P}' y='{ty - 6:.0f}' text-anchor='end' class='lbl' "
             f"fill='{C['gold']}'>cible ≤ {fnum(cible_morts)}</text>")
    path = " ".join(f"{'M' if i == 0 else 'L'}{XY(i, r['deaths'])[0]:.1f} "
                    f"{XY(i, r['deaths'])[1]:.1f}" for i, r in enumerate(pts))
    dots = "".join(
        f"<circle cx='{XY(i, r['deaths'])[0]:.1f}' cy='{XY(i, r['deaths'])[1]:.1f}' r='3.4' "
        f"fill='{C['blood']}'><title>{r['dt']:%d.%m %H:%M} — {r['champion']} : "
        f"{r['deaths']} morts ({'V' if r['win'] else 'D'})</title></circle>"
        for i, r in enumerate(pts))
    return (f"<svg viewBox='0 0 {W} {H}' role='img' "
            f"aria-label='Morts par partie, {len(pts)} dernières'>"
            f"{grid}{cible}<path d='{path}' fill='none' stroke='{C['blood']}' "
            f"stroke-width='2'/>{dots}</svg>")


def svg_heures(heures):
    if not heures:
        return "<p class='vide'>Pas encore assez de parties par créneau.</p>"
    W, H, P = 560, 190, 26
    bw = min(44, (W - 2 * P) / len(heures) - 10)
    out = []
    y50 = H - P - (H - 2 * P) * 50 / 100
    out.append(f"<line x1='{P}' y1='{y50:.0f}' x2='{W - P}' y2='{y50:.0f}' "
               f"stroke='{C['line']}' stroke-width='1.5' stroke-dasharray='3 4'/>"
               f"<text x='{P - 7}' y='{y50 + 4:.0f}' text-anchor='end' class='tick'>50%</text>")
    for i, (h, wr, n) in enumerate(heures):
        x = P + i * (W - 2 * P) / len(heures) + 5
        bh = max(3, (H - 2 * P) * wr / 100)
        y = H - P - bh
        out.append(
            f"<rect x='{x:.0f}' y='{y:.0f}' width='{bw:.0f}' height='{bh:.0f}' rx='4' "
            f"fill='{C['teal']}' opacity='.9'><title>{h}h : {wr}% sur {n} parties</title></rect>"
            f"<text x='{x + bw / 2:.0f}' y='{y - 6:.0f}' text-anchor='middle' "
            f"class='lbl' fill='{C['bone']}'>{wr}%</text>"
            f"<text x='{x + bw / 2:.0f}' y='{H - P + 15:.0f}' text-anchor='middle' "
            f"class='tick'>{h}h·{n}p</text>")
    return (f"<svg viewBox='0 0 {W} {H}' role='img' "
            f"aria-label='Winrate par heure de session'>{''.join(out)}</svg>")


def svg_heatmap(deaths):
    """Carte de chaleur des morts : densité par cellules sur une rampe
    thermique (violet -> corail -> ambre), repères de la carte (tours,
    Baron, Drake), et couche de points précis au survol."""
    S = 460
    N = 26                                   # grille N x N
    cell = S / N
    k = S / 15000
    defs = f"""<defs>
      <filter id='flou' x='-20%' y='-20%' width='140%' height='140%'>
        <feGaussianBlur stdDeviation='9'/>
      </filter>
      <linearGradient id='leg' x1='0' y1='0' x2='1' y2='0'>
        <stop offset='0%' stop-color='#4c3b9e'/>
        <stop offset='45%' stop-color='#a855f7'/>
        <stop offset='75%' stop-color='#ff5d73'/>
        <stop offset='100%' stop-color='#ffd166'/>
      </linearGradient>
    </defs>"""
    # Fond de carte : rivière, lanes, bases, tours et fosses d'objectifs
    TOURS = [(981, 10441), (1512, 6699), (1169, 4287), (5846, 6396),
             (5048, 4812), (3651, 3696), (10504, 1029), (6919, 1483),
             (4281, 1253), (4318, 13875), (7943, 13411), (10481, 13650),
             (8955, 8510), (9767, 10113), (11134, 11207), (13866, 4505),
             (13327, 8226), (13624, 10572)]
    tours_svg = "".join(
        f"<rect x='{x * k - 3:.0f}' y='{S - y * k - 3:.0f}' width='6' "
        f"height='6' fill='{C['fog']}' opacity='.55' "
        f"transform='rotate(45 {x * k:.0f} {S - y * k:.0f})'/>"
        for x, y in TOURS)
    fosses = (f"<circle cx='{5007 * k:.0f}' cy='{S - 10471 * k:.0f}' r='13' "
              f"fill='none' stroke='{C['fog']}' stroke-width='1.4' "
              f"opacity='.6' stroke-dasharray='3 3'/>"
              f"<text x='{5007 * k:.0f}' y='{S - 10471 * k - 17:.0f}' "
              f"class='tick' text-anchor='middle'>Baron</text>"
              f"<circle cx='{9866 * k:.0f}' cy='{S - 4414 * k:.0f}' r='13' "
              f"fill='none' stroke='{C['fog']}' stroke-width='1.4' "
              f"opacity='.6' stroke-dasharray='3 3'/>"
              f"<text x='{9866 * k:.0f}' y='{S - 4414 * k + 26:.0f}' "
              f"class='tick' text-anchor='middle'>Drake</text>")
    fond = (f"<rect width='{S}' height='{S}' rx='6' fill='#101024'/>"
            f"<line x1='-8' y1='-8' x2='{S + 8}' y2='{S + 8}' stroke='#2b2b5c' "
            f"stroke-width='58' stroke-linecap='round' opacity='.85'/>"
            f"<line x1='-8' y1='-8' x2='{S + 8}' y2='{S + 8}' stroke='#3d3d7a' "
            f"stroke-width='22' stroke-linecap='round' opacity='.7'/>"
            f"<line x1='8' y1='{S - 8}' x2='{S - 8}' y2='8' stroke='#33335f' "
            f"stroke-width='16' stroke-linecap='round' opacity='.8'/>"
            f"<path d='M 20 {S - 20} L 20 24 Q 20 16 28 16 L {S - 20} 16' "
            f"fill='none' stroke='#33335f' stroke-width='14' "
            f"stroke-linecap='round' opacity='.75'/>"
            f"<path d='M 20 {S - 16} L {S - 28} {S - 16} Q {S - 20} {S - 16} "
            f"{S - 20} {S - 24} L {S - 20} 20' fill='none' stroke='#33335f' "
            f"stroke-width='14' stroke-linecap='round' opacity='.75'/>"
            + tours_svg + fosses)
    # Densité par cellule + couche de points
    compte, pts = {}, []
    for x, y, ts_s, killer, champ, mts in deaths[-500:]:
        sx, sy = x * k, S - y * k
        i = min(N - 1, max(0, int(sx // cell)))
        j = min(N - 1, max(0, int(sy // cell)))
        compte[(i, j)] = compte.get((i, j), 0) + 1
        pts.append(f"<circle cx='{sx:.0f}' cy='{sy:.0f}' r='3' "
                   f"fill='#ffd166' stroke='#101024' stroke-width='.6'>"
                   f"<title>min {ts_s // 60} — {champ} tué par {killer}"
                   f"</title></circle>")
    # Lissage par noyau : chaque mort diffuse sa chaleur sur les cellules
    # voisines — des ZONES en dégradé, pas une mosaïque de points. Une mort
    # isolée reste sous le plancher de visibilité.
    NOYAU = [(0, 0, 1.0),
             (1, 0, .6), (-1, 0, .6), (0, 1, .6), (0, -1, .6),
             (1, 1, .35), (1, -1, .35), (-1, 1, .35), (-1, -1, .35),
             (2, 0, .15), (-2, 0, .15), (0, 2, .15), (0, -2, .15)]
    dens = {}
    for (i, j), n in compte.items():
        for di, dj, w in NOYAU:
            ii, jj = i + di, j + dj
            if 0 <= ii < N and 0 <= jj < N:
                dens[(ii, jj)] = dens.get((ii, jj), 0) + n * w
    mx = max(dens.values()) if dens else 1
    STOPS = [(0.0, (76, 59, 158), .12), (0.45, (168, 85, 247), .50),
             (0.75, (255, 93, 115), .78), (1.0, (255, 209, 102), .95)]

    def rampe(t):
        for (t0, c0, o0), (t1, c1, o1) in zip(STOPS, STOPS[1:]):
            if t <= t1:
                f_ = 0 if t1 == t0 else (t - t0) / (t1 - t0)
                c = tuple(round(a + (b - a) * f_) for a, b in zip(c0, c1))
                return f"rgb({c[0]},{c[1]},{c[2]})", o0 + (o1 - o0) * f_
        return f"rgb{STOPS[-1][1]}", STOPS[-1][2]
    heat = []
    for (i, j), v in sorted(dens.items(), key=lambda kv: kv[1]):
        t = (v / mx) ** 0.7
        if t < 0.07:
            continue
        col, op = rampe(t)
        heat.append(f"<rect x='{i * cell:.1f}' y='{j * cell:.1f}' "
                    f"width='{cell + 0.6:.1f}' height='{cell + 0.6:.1f}' "
                    f"fill='{col}' opacity='{op:.2f}'/>")
    legend = (f"<rect x='{S - 150}' y='{S - 26}' width='96' height='7' "
              f"rx='3.5' fill='url(#leg)'/>"
              f"<text x='{S - 150}' y='{S - 32}' class='tick'>rare</text>"
              f"<text x='{S - 54}' y='{S - 32}' class='tick' "
              f"text-anchor='end'>dense</text>"
              f"<text x='14' y='{S - 14}' class='tick'>ta base</text>"
              f"<text x='{S - 14}' y='20' class='tick' "
              f"text-anchor='end'>base ennemie</text>")
    return f"""
<div class="carte-outils">
  <button class="seg seg-on" data-couche="chaleur" type="button">Chaleur</button>
  <button class="seg" data-couche="points" type="button">Points</button>
</div>
<svg viewBox='0 0 {S} {S}' role='img' aria-label='Carte de chaleur de tes morts'>
  {defs}{fond}
  <g id='couche-chaleur' filter='url(#flou)'>{''.join(heat)}</g>
  <g id='couche-points' style='display:none'>{''.join(pts)}</g>
  {legend}
</svg>
<script>
document.querySelectorAll('.carte-outils .seg').forEach(function(b) {{
  b.addEventListener('click', function() {{
    document.querySelectorAll('.carte-outils .seg').forEach(
      function(x) {{ x.classList.remove('seg-on'); }});
    b.classList.add('seg-on');
    document.getElementById('couche-chaleur').style.display =
      b.dataset.couche === 'chaleur' ? '' : 'none';
    document.getElementById('couche-points').style.display =
      b.dataset.couche === 'points' ? '' : 'none';
  }});
}});
</script>"""


def rail_campagne(rank, campagne):
    if not rank or not campagne or not campagne.get("baseline"):
        return ""
    cur = abs_lp(rank.get("tier", ""), rank.get("rank", ""), rank.get("leaguePoints", 0))
    if cur is None:
        return ""
    base = campagne["baseline"]
    peak = campagne.get("peak") or {"abs": cur, "txt": ""}
    palier_abs = (max(cur, peak["abs"]) // 400 + 1) * 400
    palier_nom = TIERS_FR.get(TIERS[min(palier_abs // 400, 9)], "palier suivant")
    lo, hi = base["abs"] - 60, palier_abs + 40
    W = 560

    def X(v):
        return max(6, min(W - 6, (v - lo) / (hi - lo) * W))

    marks = [(base["abs"], f"départ {base.get('date', '')}", C["fog"]),
             (palier_abs, palier_nom, C["teal"])]
    if peak["abs"] > base["abs"] + 20:
        marks.insert(1, (peak["abs"], "ton record", C["gold"]))
    mk = "".join(
        f"<line x1='{X(v):.0f}' y1='16' x2='{X(v):.0f}' y2='34' stroke='{col}' "
        f"stroke-width='2'/><text x='{X(v):.0f}' y='48' text-anchor='middle' "
        f"class='tick' fill='{col}'>{lab}</text>"
        for v, lab, col in marks)
    fill_w = max(0, X(cur) - X(base["abs"]))
    return (f"<svg viewBox='0 0 {W} 54' role='img' aria-label='Progression de fin de saison'>"
            f"<rect x='0' y='21' width='{W}' height='8' rx='4' fill='#1d1d35'/>"
            f"<rect x='{X(base['abs']):.0f}' y='21' width='{fill_w:.0f}' height='8' rx='4' "
            f"fill='{C['gold']}' opacity='.8'/>"
            f"{mk}<circle cx='{X(cur):.0f}' cy='25' r='7' fill='{C['bone']}' "
            f"stroke='{C['gold']}' stroke-width='2'>"
            f"<title>Position actuelle</title></circle></svg>")


def serie_morts(rows, cible):
    """(série en cours, record) de parties d'affilée à ≤ cible morts."""
    s = 0
    for r in reversed(rows):
        if r["deaths"] <= cible:
            s += 1
        else:
            break
    best = suite = 0
    for r in rows:
        suite = suite + 1 if r["deaths"] <= cible else 0
        best = max(best, suite)
    return s, best


JOURS_FR = ["lundi", "mardi", "mercredi", "jeudi", "vendredi",
            "samedi", "dimanche"]


def briefing_html(rows, agg, rank, campagne, pool, cib):
    """Le mot du coach — écrit en français depuis l'état réel de la
    campagne, pas une grille de chiffres."""
    if not rows:
        return ""
    r = rush_cfg()
    typ = r.get("type", "palier")
    today = date.today()
    lignes = []
    try:
        nom = json.loads(CONFIG_PATH.read_text(
            encoding="utf-8")).get("riot_id", "")
    except Exception:
        nom = ""
    # 1 — le jour de la campagne
    dep = (campagne or {}).get("rush_depart") or {}
    try:
        fin = date.fromisoformat(r.get("fin", ""))
    except (TypeError, ValueError):
        fin = FIN_DE_SAISON
    jrest = max(0, (fin - today).days + 1)
    if r.get("actif") and dep.get("date"):
        try:
            j = (today - date.fromisoformat(dep["date"])).days + 1
            lignes.append(f"Jour <b>{j}</b> de la campagne"
                          + (f", {nom}" if nom else "")
                          + f" — <b>{jrest}</b> jours de jeu restants.")
        except ValueError:
            pass
    # 2 — LA UNE : l'état d'esprit du jour, en une phrase qui frappe
    if typ == "discipline":
        s, best = serie_morts(rows, cib["deaths"])
        une = (f"Série propre : <b>{s}</b> d'affilée"
               + (f" — record {best}." if best > s else ". Record en cours.")
               + " On la protège.")
    elif agg["n"] >= 30 and agg["r20_wr"] >= agg["wr"] + 8:
        une = (f"<b>EN FEU.</b> {agg['r20_wr']} % sur les 20 dernières — "
               f"blocs courts, protège la série.")
    elif agg["n"] >= 30 and agg["r20_wr"] <= agg["wr"] - 8:
        une = (f"<b>ON COUPE.</b> {agg['r20_wr']} % sur 20 — trois parties, "
               f"titulaires, rien d'autre.")
    elif lignes:
        une = lignes[0] + " <b>Une</b> victoire nette suffit."
        lignes = []
    else:
        une = f"<b>{agg['n']}</b> parties au compteur. Le contrat tient."
    jour_meta = ""
    if lignes:          # la ligne « Jour X » n'a pas servi dans la une
        jour_meta = (lignes[0].replace("<b>", "").replace("</b>", "")
                     .rstrip(".") + " · ")
    # 3 — le contexte, en prose de coach
    jmap = (campagne or {}).get("jours_abs") or {}
    hier = today - timedelta(days=1)
    n_hier = sum(1 for x in rows if x["day"] == hier)
    delta_b = ""
    if str(hier) in jmap:
        avant = [k for k in sorted(jmap) if k < str(hier)]
        if avant:
            d = jmap[str(hier)] - jmap[avant[-1]]
            coul = C["teal"] if d >= 0 else C["blood"]
            delta_b = (f"<b style='color:{coul}'>"
                       f"{'+' if d >= 0 else ''}{d} LP</b>")
    we = today.weekday() >= 5
    budget = r["budget_weekend"] if we else r["budget_semaine"]
    fenetres = r["fenetres_weekend" if we else "fenetres_semaine"]
    tit = ", ".join(sorted(pool["tit"])) or "tes mains"
    nem = nemesis(rows)
    prose = []
    if jour_meta:
        prose.append(jour_meta.rstrip(" · ") + ".")
    if n_hier:
        ph = f"Hier : {n_hier} partie(s)"
        if delta_b:
            ph += f", soldées à {delta_b}"
        prose.append(ph + ". Le livre de comptes ne négocie pas — "
                     "on repart de là, pas d'ailleurs.")
    elif r.get("actif"):
        prose.append("Hier : repos. La campagne reprend aujourd'hui, "
                     "jambes fraîches — c'est un avantage, pas un retard.")
    prose.append(f"Aujourd'hui ({JOURS_FR[today.weekday()]}), ta fenêtre : "
                 f"{fenetres}. Budget du jour : <b>{budget}</b> parties, "
                 f"{agg['auj']} déjà jouée(s), et le couvre-feu tombe à "
                 f"<b>{r['couvre_feu']}</b> — après, plus une seule file.")
    prose.append(f"Côté picks, <b>{tit}</b> portent la campagne"
                 + (f" — et <b>{nem[0]}</b> se bannit par réflexe "
                    f"({nem[2]} % contre lui sur {nem[1]} parties)."
                    if nem else ", et rien d'autre ne monte sur le pont."))
    corps = "".join(f"<p class='br'>{p}</p>" for p in prose)
    return (f"<div class='panneau briefing'><h2>Le briefing</h2>"
            f"<p class='une'>{une}</p>"
            f"<details class='plus'><summary>le brief complet</summary>"
            f"{corps}</details></div>")


def pe_hero(rows, campagne, rank, pool):
    """Le bandeau façon Pékin Express : blason actuel · cheval du rush
    (art splash) · blason objectif — tout centré, lisible en 1 seconde."""
    r = rush_cfg()
    tier = (rank or {}).get("tier", "")
    div = (rank or {}).get("rank", "")
    lp = (rank or {}).get("leaguePoints", 0)
    obj = (r.get("objectif") or "").upper()
    if obj not in TIERS:          # objectif auto : le palier au-dessus
        obj = (TIERS[min(TIERS.index(tier) + 1, 9)]
               if tier in TIERS else "")
    cur = abs_lp(tier, div, lp) if tier else None
    obj_abs = abs_lp(obj, "IV", 0) if obj else None
    rd = (campagne or {}).get("rush_depart") or {}
    dep = rd.get("abs")
    pct, rest = 0, "—"
    if cur is not None and obj_abs:
        rest = max(0, obj_abs - cur)
        if dep is not None and obj_abs > dep:
            pct = max(0, min(100,
                             round(100 * (cur - dep) / (obj_abs - dep))))
    try:
        jrest = max(0, (date.fromisoformat(r.get("fin", "2027-01-06"))
                        - date.today()).days)
    except Exception:
        jrest = "?"
    sem = date.fromordinal(date.today().toordinal() - 7)
    cheval, ch_l, best = None, "", (-1.0, -1)
    for c_ in sorted(pool["tit"]):
        rs = [x for x in rows if x["champion"] == c_]
        if not rs:
            continue
        n, w = len(rs), sum(x["win"] for x in rs)
        rw = [x for x in rs if x["day"] >= sem]
        nw, ww = len(rw), sum(x["win"] for x in rw)
        score = (ww / nw if nw >= 3 else w / n, n)
        if score > best:
            best, cheval = score, c_
            ch_l = (f"{ww}V·{nw - ww}D cette semaine · "
                    f"{round(100 * w / n)} % saison ({n} p.)")
    if not cheval:
        return ""

    def blason(t):
        return ("https://raw.communitydragon.org/latest/plugins/"
                "rcp-fe-lol-static-assets/global/default/images/"
                "ranked-emblem/emblem-" + t.lower() + ".png") if t else ""

    art = (f"https://ddragon.leagueoflegends.com/cdn/img/champion/"
           f"splash/{cheval}_0.jpg")
    c_act = couleur_rang(tier) if tier else C["fog"]
    c_obj = couleur_rang(obj) if obj else C["fog"]
    obj_nom = f"{TIERS_FR.get(obj, obj)} IV" if obj else "—"
    dep_t = f" · départ : {rd.get('txt')}" if rd.get("txt") else ""
    return f"""<div class="panneau pe">
<div class="pe-g">
  <div class="pe-b">
    <img src="{blason(tier)}" alt=""
      onerror="this.style.display='none'">
    <p class="pe-rang" style="color:{c_act}">{TIERS_FR.get(tier, tier) or '—'} {DIVS_FR.get(div, '')}</p>
    <p class="pe-lp mono">{lp} LP</p>
    <p class="pe-s">aujourd'hui</p>
  </div>
  <div class="pe-ch">
    <img class="pe-art" src="{art}" alt=""
      onerror="this.style.visibility='hidden'">
    <div class="pe-voile"></div>
    <div class="pe-chin">
      <p class="pe-chip">LE CHEVAL DU RUSH</p>
      <p class="pe-nom">{cheval}</p>
      <p class="pe-wrr">{ch_l}</p>
    </div>
  </div>
  <div class="pe-b">
    <img src="{blason(obj)}" alt="" onerror="this.style.display='none'">
    <p class="pe-rang" style="color:{c_obj}">{obj_nom}</p>
    <p class="pe-lp mono">{rest} LP restants</p>
    <p class="pe-s">objectif · J-{jrest}</p>
  </div>
</div>
<div class="pe-bar"><i style="width:{pct}%"></i></div>
<p class="pe-s" style="margin-top:7px">{pct} % du chemin parcouru{dep_t}</p>
</div>"""


def stats_jour(rows, agg, campagne, cib):
    """TES chiffres, en tête de page : la session du jour d'abord."""
    r = rush_cfg()
    today = date.today()
    auj = [x for x in rows if x["day"] == today]
    v = sum(1 for x in auj if x["win"])
    p_ = len(auj) - v
    jmap = (campagne or {}).get("jours_abs") or {}
    lp_txt, lp_col = "—", C["fog"]
    if str(today) in jmap:
        avant = [k for k in sorted(jmap) if k < str(today)]
        if avant:
            dl = jmap[str(today)] - jmap[avant[-1]]
            lp_txt = f"{'+' if dl >= 0 else ''}{dl}"
            lp_col = C["teal"] if dl >= 0 else C["blood"]
    we = today.weekday() >= 5
    budget = r.get("budget_weekend" if we else "budget_semaine", 6)
    jour_col = (C["teal"] if v > p_ else
                C["blood"] if p_ > v else C["bone"])
    wr20 = agg.get("r20_wr")
    wr_txt = f"{wr20}%" if wr20 is not None else "—"
    wr_col = (C["fog"] if wr20 is None else C["teal"] if wr20 >= 55
              else C["blood"] if wr20 < 48 else C["bone"])
    m20 = agg.get("r20_deaths")
    m_txt = fnum(m20) if m20 is not None else "—"
    m_col = (C["fog"] if m20 is None else
             C["teal"] if m20 <= cib["deaths"] else C["blood"])
    cf = r.get("couvre_feu", "20:30")
    return f"""<div class="grille-kpi">
  <div class='carte'><p class='k-l'>Aujourd'hui</p>
    <p class='k-v' style='color:{jour_col}'>{v}V · {p_}D</p>
    <p class='k-c'>{len(auj)}/{budget} du budget · couvre-feu {cf}</p></div>
  <div class='carte'><p class='k-l'>LP du jour</p>
    <p class='k-v' style='color:{lp_col}'>{lp_txt}</p>
    <p class='k-c'>mesuré au rang, pas à l'estime</p></div>
  <div class='carte'><p class='k-l'>Forme — 20 dernières</p>
    <p class='k-v' style='color:{wr_col}'>{wr_txt}</p>
    <p class='k-c'>winrate saison : {agg.get('wr', '—')} %</p></div>
  <div class='carte'><p class='k-l'>Morts / partie</p>
    <p class='k-v' style='color:{m_col}'>{m_txt}</p>
    <p class='k-c'>contrat ≤ {fnum(cib['deaths'])} · 20 dernières</p></div>
</div>"""


def panneau_campagne_stats(rows, campagne, rank, pool):
    """Depuis le départ du rush : LP, bilan, détail par champion — le
    vrai suivi de l'objectif de compte, depuis le premier jour."""
    rd = (campagne or {}).get("rush_depart") or {}
    if not rd.get("date"):
        return ""
    try:
        d0 = date.fromisoformat(rd["date"])
    except Exception:
        return ""
    rr = [r for r in rows if r["day"] >= d0]
    if not rr:
        return ""
    v = sum(1 for r in rr if r["win"])
    p_ = len(rr) - v
    wr = round(100 * v / len(rr))
    wr_c = C["teal"] if wr >= 55 else C["blood"] if wr < 48 else C["bone"]
    cur_abs = (abs_lp(rank.get("tier", ""), rank.get("rank", ""),
                      rank.get("leaguePoints", 0)) if rank else None)
    lp_txt, lp_c = "—", C["fog"]
    if cur_abs is not None and rd.get("abs") is not None:
        d_lp = cur_abs - rd["abs"]
        lp_txt = f"{'+' if d_lp >= 0 else ''}{d_lp}"
        lp_c = C["teal"] if d_lp >= 0 else C["blood"]
    nj = max(1, (date.today() - d0).days + 1)
    jmap = (campagne or {}).get("jours_abs") or {}
    cles = sorted(k for k in jmap if k >= rd["date"])
    best_txt = "—"
    if cles:
        sauts = []
        if rd.get("abs") is not None:
            sauts.append((jmap[cles[0]] - rd["abs"], cles[0]))
        sauts += [(jmap[b] - jmap[a], b) for a, b in zip(cles, cles[1:])]
        if sauts:
            m, mj = max(sauts)
            best_txt = (f"{'+' if m >= 0 else ''}{m} LP "
                        f"({date.fromisoformat(mj).strftime('%d.%m')})")
    cstats = {}
    for r in rr:
        n, w = cstats.get(r["champion"], (0, 0))
        cstats[r["champion"]] = (n + 1, w + r["win"])
    lignes = []
    for c_, (n, w) in sorted(cstats.items(), key=lambda kv: -kv[1][0]):
        wrc = round(100 * w / n)
        cc = (C["teal"] if wrc >= 55 else
              C["blood"] if wrc < 48 else C["bone"])
        dans = c_ in pool["tit"] or c_ in pool["situ"]
        marque = ("" if dans else
                  f" <span style='color:{C['blood']};font-size:10px'>"
                  f"HORS POOL</span>")
        lignes.append(
            f"<tr><td class='cell-champ'>{img_champ(c_)}<span>{c_}{marque}"
            f"</span></td><td>{n}</td><td>{w}V·{n - w}D</td>"
            f"<td class='mono' style='color:{cc}'>{wrc}%</td></tr>")
    dep_aff = d0.strftime("%d.%m")
    return f"""<div class="panneau" style="margin-bottom:16px">
<h2>Depuis le départ du rush — le {dep_aff}</h2>
<div class="grille-kpi" style="margin-bottom:12px">
  <div class='carte'><p class='k-l'>LP gagnés</p>
    <p class='k-v' style='color:{lp_c}'>{lp_txt}</p>
    <p class='k-c'>départ : {rd.get('txt', '?')}</p></div>
  <div class='carte'><p class='k-l'>Bilan</p>
    <p class='k-v' style='color:{wr_c}'>{v}V · {p_}D</p>
    <p class='k-c'>{wr} % sur {len(rr)} parties</p></div>
  <div class='carte'><p class='k-l'>Rythme</p>
    <p class='k-v'>{fnum(len(rr) / nj)}</p>
    <p class='k-c'>parties / jour · {nj} j de campagne</p></div>
  <div class='carte'><p class='k-l'>Meilleure journée</p>
    <p class='k-v' style='font-size:19px'>{best_txt}</p>
    <p class='k-c'>mesurée au rang</p></div>
</div>
<table><tr><th>Champion</th><th>P.</th><th>Bilan</th><th>WR</th></tr>
{''.join(lignes)}</table>
<p class="note">Ce tableau ne compte que les parties depuis le {dep_aff} —
ta campagne, rien d'autre.</p>
</div>"""


def panneau_rush(rank, campagne, agg):
    """Le plan de rush de fin de saison, chiffré en direct depuis le rang."""
    r = rush_cfg()
    if not r.get("actif") or not rank:
        return ""
    cur = abs_lp(rank.get("tier", ""), rank.get("rank", ""),
                 rank.get("leaguePoints", 0))
    if cur is None:
        return ""
    typ = r.get("type", "palier")
    if typ == "record":
        peak = (campagne or {}).get("peak") or {}
        if peak.get("abs") is None or not peak.get("txt"):
            return ""
        cible_abs = peak["abs"] + 1
        obj_fr = "battre ton record"
        cible_s = f"au-delà de {peak['txt']}"
    else:
        obj = (r.get("objectif") or "").upper()
        if obj not in TIERS:
            t = rank.get("tier", "")
            obj = TIERS[min(TIERS.index(t) + 1, 9)] if t in TIERS else "DIAMOND"
        cible_abs = TIERS.index(obj) * 400
        obj_fr = TIERS_FR.get(obj, obj)
        cible_s = (f"jusqu'à {obj_fr} 4"
                   if obj not in ("MASTER", "GRANDMASTER", "CHALLENGER")
                   else f"jusqu'à {obj_fr}")
    try:
        fin = date.fromisoformat(r.get("fin", ""))
    except (TypeError, ValueError):
        fin = FIN_DE_SAISON
    jours = (fin - date.today()).days + 1          # aujourd'hui compte
    if jours <= 0:
        return ""
    lp_rest = cible_abs - cur
    we = date.today().weekday() >= 5
    budget = r["budget_weekend"] if we else r["budget_semaine"]
    auj = agg["auj"]

    if lp_rest <= 0:
        gagne = "Record battu" if typ == "record" else f"{obj_fr} atteint"
        return (f"<div class='panneau rush'><h2>🏁 Le rush</h2>"
                f"<p class='ok'><b>{gagne}</b> — objectif rempli avec "
                f"{jours} jour(s) d'avance. Maintenant on protège : pool "
                f"strict, blocs courts, couvre-feu {r['couvre_feu']}.</p></div>")

    nets = -(-lp_rest // 20)                       # victoires nettes à ±20 LP
    pace_req = lp_rest / jours
    g58 = -(-nets * 100 // 16)                     # parties nécessaires à 58 %
    g60 = nets * 5                                 # … et à 60 %

    depart = (campagne or {}).get("rush_depart") or {}
    pace_html = ("<p class='r-v' style='color:var(--fog)'>—</p>"
                 "<p class='r-s'>mesure dès demain</p>")
    if depart.get("date"):
        try:
            ecoules = (date.today()
                       - date.fromisoformat(depart["date"])).days
        except ValueError:
            ecoules = 0
        if ecoules >= 1:
            pace_reel = (cur - depart["abs"]) / ecoules
            col = (C["teal"] if pace_reel >= pace_req else
                   C["gold"] if pace_reel >= pace_req * 0.6 else C["blood"])
            pace_html = (f"<p class='r-v' style='color:{col}'>"
                         f"{'+' if pace_reel >= 0 else ''}{fnum(pace_reel)}</p>"
                         f"<p class='r-s'>LP/jour depuis le départ</p>")
    col_auj = C["teal"] if auj <= budget else C["blood"]
    fenetres = r["fenetres_weekend" if we else "fenetres_semaine"]
    mot = r.get("mot_d_ordre") or ""
    mot_html = f"<p class='note'><b>Mot d'ordre :</b> {mot}</p>" if mot else ""

    def carte(l, v, s, coul=None):
        style = f" style='color:{coul}'" if coul else ""
        return (f"<div class='r-c'><p class='r-l'>{l}</p>"
                f"<p class='r-v'{style}>{v}</p><p class='r-s'>{s}</p></div>")

    return f"""<div class='panneau rush'>
  <h2>🏁 Le rush — {obj_fr} avant le {fin.strftime('%d.%m')}</h2>
  <div class='r-grid'>
    {carte("Jours de jeu", jours, "aujourd'hui compris")}
    {carte("LP restants", lp_rest, cible_s)}
    {carte("Victoires nettes", nets, f"≈ {g58} parties à 58 %")}
    {carte("Rythme requis", fnum(pace_req), "LP par jour")}
    <div class='r-c'><p class='r-l'>Rythme réel</p>{pace_html}</div>
    {carte("Aujourd'hui", f"{auj}/{budget}", "parties / budget du jour", col_auj)}
  </div>
  {mot_html}
</div>"""


def img_champ(nom):
    """Portrait officiel du champion (CommunityDragon, sans version à gérer)."""
    return (f"<img class='face' alt='' loading='lazy' "
            f"src='https://cdn.communitydragon.org/latest/champion/{nom}"
            f"/square' onerror=\"this.style.visibility='hidden'\">")


def rel_temps(dt):
    m = int((datetime.now() - dt).total_seconds() // 60)
    if m < 60:
        return f"il y a {max(1, m)} min"
    if m < 1440:
        return f"il y a {m // 60} h"
    return f"il y a {m // 1440} j"


def feed_html(rows):
    """Le fil des dernières parties — portraits, résultat, KDA, fraîcheur."""
    out = []
    for r in reversed(rows[-14:]):
        cls = "fd-g" if r["win"] else "fd-p"
        out.append(
            f"<div class='fd {cls}'>{img_champ(r['champion'])}"
            f"<div class='fd-mid'><b>{r['champion']}</b>"
            f"<span class='mono fd-kda'>{r['kills']}/{r['deaths']}/"
            f"{r['assists']}</span></div>"
            f"<div class='fd-fin'><span class='fd-res'>"
            f"{'Victoire' if r['win'] else 'Défaite'}</span>"
            f"<span class='fd-t'>{rel_temps(r['dt'])}</span></div></div>")
    return "".join(out) or "<p class='vide'>Aucune partie en base.</p>"


def svg_lp(jours_abs, rank, campagne):
    """LE graphe de campagne : tes LP jour par jour, avec le record et
    l'objectif en lignes de mire — l'esprit tracker du challenge."""
    pts = sorted((jours_abs or {}).items())[-31:]
    if len(pts) < 2:
        return ("<p class='vide'>Le graphe se dessine dès deux jours de "
                "synchro — reviens demain, la première ligne t'attendra.</p>")
    vals = [v for _, v in pts]
    r = rush_cfg()
    cible = None
    if r.get("actif") and rank and r.get("type", "palier") != "record":
        obj = (r.get("objectif") or "").upper()
        if obj not in TIERS:
            t = rank.get("tier", "")
            obj = TIERS[min(TIERS.index(t) + 1, 9)] if t in TIERS else None
        if obj:
            cible = TIERS.index(obj) * 400
    peak = ((campagne or {}).get("peak") or {}).get("abs")
    lo = min(vals) - 30
    hi = max(vals) + 30
    if peak and peak <= max(vals) + 260:
        hi = max(hi, peak + 25)
    if cible and cible <= max(vals) + 260:
        hi = max(hi, cible + 25)
    W, H, P = 860, 250, 38

    def X(i):
        return P + i * (W - 2 * P) / (len(pts) - 1)

    def Y(v):
        return H - P - (H - 2 * P) * (v - lo) / max(1, hi - lo)

    def nom_abs(v):
        if v >= 2800:
            return "M+"
        t = TIERS[int(v) // 400]
        lettres = {"IRON": "Fer ", "BRONZE": "Br ", "SILVER": "Ar ",
                   "GOLD": "Or ", "PLATINUM": "Pl ", "EMERALD": "É",
                   "DIAMOND": "D"}
        return f"{lettres.get(t, t[:2])}{4 - (int(v) % 400) // 100}"
    grid = ""
    for g in range((int(lo) // 100 + 1) * 100, int(hi) + 1, 100):
        grid += (f"<line x1='{P}' y1='{Y(g):.0f}' x2='{W - P}' "
                 f"y2='{Y(g):.0f}' stroke='{C['line']}' opacity='.5'/>"
                 f"<text x='{P - 8}' y='{Y(g) + 4:.0f}' text-anchor='end' "
                 f"class='tick'>{nom_abs(g)}</text>")
    reperes = ""
    if peak and lo < peak < hi:
        reperes += (f"<line x1='{P}' y1='{Y(peak):.0f}' x2='{W - P}' "
                    f"y2='{Y(peak):.0f}' stroke='{C['gold']}' "
                    f"stroke-dasharray='5 5' opacity='.85'/>"
                    f"<text x='{W - P}' y='{Y(peak) - 6:.0f}' "
                    f"text-anchor='end' class='lbl' fill='{C['gold']}'>"
                    f"ton record</text>")
    if cible and lo < cible < hi:
        reperes += (f"<line x1='{P}' y1='{Y(cible):.0f}' x2='{W - P}' "
                    f"y2='{Y(cible):.0f}' stroke='{C['teal']}' "
                    f"stroke-dasharray='5 5' opacity='.9'/>"
                    f"<text x='{W - P}' y='{Y(cible) - 6:.0f}' "
                    f"text-anchor='end' class='lbl' fill='{C['teal']}'>"
                    f"objectif</text>")
    chemin = " ".join(f"{'M' if i == 0 else 'L'}{X(i):.1f} {Y(v):.1f}"
                      for i, (_, v) in enumerate(pts))
    aire = chemin + f" L{X(len(pts) - 1):.1f} {H - P} L{X(0):.1f} {H - P} Z"
    pas = max(1, len(pts) // 9)
    dots = "".join(
        f"<circle cx='{X(i):.1f}' cy='{Y(v):.1f}' r='3.6' fill='{C['gold']}'>"
        f"<title>{d_} : {nom_abs(v)} · {int(v) % 100} LP</title></circle>"
        for i, (d_, v) in enumerate(pts)
        if i == len(pts) - 1 or i % pas == 0)
    dates = (f"<text x='{P}' y='{H - P + 17}' class='tick'>{pts[0][0][5:]}"
             f"</text><text x='{W - P}' y='{H - P + 17}' text-anchor='end' "
             f"class='tick'>{pts[-1][0][5:]}</text>")
    return (f"<svg viewBox='0 0 {W} {H}' role='img' aria-label='Progression "
            f"LP jour par jour'><defs><linearGradient id='lpa' x1='0' y1='0' "
            f"x2='0' y2='1'><stop offset='0%' stop-color='{C['gold']}' "
            f"stop-opacity='.32'/><stop offset='100%' stop-color='{C['gold']}'"
            f" stop-opacity='0'/></linearGradient></defs>{grid}{reperes}"
            f"<path d='{aire}' fill='url(#lpa)'/><path d='{chemin}' "
            f"class='trace' pathLength='1' fill='none' "
            f"stroke='{C['gold']}' stroke-width='2.5'/>"
            f"{dots}{dates}</svg>")


def fnum(v):
    """1 décimale max, sans zéro inutile : 5.0 -> 5, 7.57 -> 7.6"""
    r = round(float(v), 1)
    return str(int(r)) if r == int(r) else f"{r:.1f}"


def kpi(label, val, cible, inverse=False, unite=""):
    if val is None:
        return (f"<div class='carte'><p class='k-l'>{label}</p>"
                f"<p class='k-v' style='color:{C['fog']}'>—</p></div>")
    if cible is None:                     # ex. : CS pour un support
        return (f"<div class='carte'><p class='k-l'>{label}</p>"
                f"<p class='k-v' style='color:{C['fog']}'>{fnum(val)}{unite}</p>"
                f"<p class='k-c'>pas de cible pour ton rôle</p></div>")
    val_r = round(float(val), 1)
    ok = (val_r <= cible) if inverse else (val_r >= cible)
    col = C["teal"] if ok else C["blood"]
    signe = "≤" if inverse else "≥"
    return (f"<div class='carte'><p class='k-l'>{label}</p>"
            f"<p class='k-v' style='color:{col}'>{fnum(val)}{unite}</p>"
            f"<p class='k-c'>cible {signe} {fnum(cible)}{unite} · 20 dernières</p></div>")


def cartes_champions(rows, pool):
    """Le mur de cartes champions — ton écurie, façon client LoL :
    2 rangées de cartes, art officiel en fond, winrate en gros."""
    stats = {}
    for r in rows:
        n, w = stats.get(r["champion"], (0, 0))
        stats[r["champion"]] = (n + 1, w + r["win"])
    top = sorted(stats.items(), key=lambda kv: -kv[1][0])[:10]
    cartes = []
    for c, (n, w) in top:
        wr = round(100 * w / n)
        coul = ("var(--teal)" if wr >= 52
                else "var(--blood)" if wr <= 47 else "var(--bone)")
        statut = ("TITULAIRE" if c in pool["tit"]
                  else "SITU" if c in pool["situ"] else "")
        chip = f"<span class='cc-chip'>{statut}</span>" if statut else ""
        art = (f"https://ddragon.leagueoflegends.com/cdn/img/champion/"
               f"loading/{c}_0.jpg")
        cartes.append(
            f"<div class='cc{' cc-tit' if statut == 'TITULAIRE' else ''}'>"
            f"<img src='{art}' alt='' loading='lazy'>"
            f"<div class='cc-voile'></div>{chip}"
            f"<div class='cc-bas'><div class='cc-nom'>{c}</div>"
            f"<div class='cc-wr' style='color:{coul}'>{wr}%</div>"
            f"<div class='cc-n'>{w}V · {n - w}D — {n} parties</div>"
            f"<div class='cc-barre'><i style='width:{wr}%;"
            f"background:{coul}'></i></div></div></div>")
    return "<div class='mur-champs'>" + "".join(cartes) + "</div>"


def rendu_html(rows, deaths, rank, agg, last_sync, campagne=None, demo=False,
               duos=None, mot=None):
    jours_restants = max(0, (FIN_DE_SAISON - date.today()).days)
    role = agg["role"]
    tier = (rank or {}).get("tier", "EMERALD")
    cib = cibles_pour(role, tier)
    pool = pool_auto(rows)
    peak_txt = ((campagne or {}).get("peak") or {}).get("txt", "")
    if rank:
        tier_fr = TIERS_FR.get(rank.get("tier", ""), rank.get("tier", "?"))
        div_fr = DIVS_FR.get(rank.get("rank", ""), "")
        rang_txt = f"{tier_fr} {div_fr} · {rank.get('leaguePoints', 0)} LP"
        saison_txt = f"{rank.get('wins', '?')}V – {rank.get('losses', '?')}D en SoloQ"
    else:
        rang_txt, saison_txt = "Rang inconnu", ""

    # Le verdict du coach ----------------------------------------------------
    verdicts = verdict_coach(rows, agg, pool, cib, rank, duos)
    # Takes supplémentaires : plus d'angles, le panneau tourne dessus.
    try:                                  # l'allure du rush vers Diamant
        if rank and jours_restants > 0:
            ici = abs_lp(rank.get("tier", ""), rank.get("rank", ""),
                         int(rank.get("leaguePoints", 0) or 0))
            obj_t = (rush_cfg().get("objectif") or "").upper()
            if obj_t not in TIERS:
                obj_t = (TIERS[min(TIERS.index(rank["tier"]) + 1, 9)]
                         if rank.get("tier") in TIERS else "")
            but = abs_lp(obj_t, "IV", 0) if obj_t else None
            restants = (but - ici) if (ici is not None
                                       and but is not None) else 0
            if 0 < restants <= 800:
                par_j = restants / jours_restants
                allure = ("Le train est à l'heure — garde juste le rythme."
                          if par_j <= 20 else
                          "Ça passe, mais il faut des journées pleines."
                          if par_j <= 30 else
                          "Il faut des doubles : les week-ends décident.")
                verdicts.append((70, "info", "L'allure du rush",
                                 f"{restants} LP jusqu'à "
                                 f"{TIERS_FR.get(obj_t, obj_t)} IV en "
                                 f"{jours_restants} jours, soit "
                                 f"{par_j:.0f} LP/jour. {allure}"))
    except Exception:
        pass
    try:                                  # le champion de la semaine
        depuis = date.today().toordinal() - 7
        c7 = {}
        for r in rows:
            if r["day"].toordinal() >= depuis:
                w, n = c7.get(r["champion"], (0, 0))
                c7[r["champion"]] = (w + (1 if r["win"] else 0), n + 1)
        c7 = [(c, w, n) for c, (w, n) in c7.items() if n >= 3]
        if c7:
            c, w, n = max(c7, key=lambda x: (x[1] / x[2], x[2]))
            wr7 = round(100 * w / n)
            if wr7 >= 55:
                verdicts.append((72, "bon", "Le champion de la semaine",
                                 f"{c} : {w}V·{n - w}D sur 7 jours "
                                 f"({wr7} %). C'est lui qu'on sort en "
                                 f"game 1 tant que ça dure."))
            cp, wp, np_ = min(c7, key=lambda x: x[1] / x[2])
            if np_ and wp / np_ <= 0.4 and cp != c:
                verdicts.append((71, "mauvais", "Au banc cette semaine",
                                 f"{cp} : {wp}V·{np_ - wp}D sur 7 jours "
                                 f"({round(100 * wp / np_)} %). On le "
                                 f"laisse respirer pendant le rush."))
    except Exception:
        pass
    try:                                  # les games de fin de nuit
        tard = [r for r in rows[-150:] if r["hour"] >= 23 or r["hour"] < 2]
        if len(tard) >= 8:
            wrt = round(100 * sum(1 for r in tard if r["win"]) / len(tard))
            if wrt <= 42:
                verdicts.append((69, "mauvais", "Les games de minuit",
                                 f"{wrt} % de victoires après 23 h sur tes "
                                 f"{len(tard)} dernières tentatives. Le "
                                 f"couvre-feu n'est pas une punition, "
                                 f"c'est un winrate."))
    except Exception:
        pass
    # Rotation : un verdict déjà affiché la veille passe derrière les
    # neufs — le panneau change chaque jour, comme un vrai coach.
    vus_p = BASE / "verdicts-vus.json"
    try:
        vus = json.loads(vus_p.read_text(encoding="utf-8"))
    except Exception:
        vus = {}
    if vus.get("jour") != str(date.today()):
        vus = {"jour": str(date.today()),
               "veille": vus.get("titres", []), "titres": []}
    deja = set(vus.get("veille", []))
    verdicts = (sorted([x for x in verdicts if x[2] not in deja],
                       key=lambda x: -x[0])
                + sorted([x for x in verdicts if x[2] in deja],
                         key=lambda x: -x[0]))
    if not demo:
        try:
            vus["titres"] = [t for _, _, t, _ in verdicts[:8]]
            vus_p.write_text(json.dumps(vus, ensure_ascii=False),
                             encoding="utf-8")
        except Exception:
            pass
    # Le panneau est VIVANT : il tourne tout seul entre plusieurs takes
    # (fondu toutes les ~25 s, départ aléatoire à chaque ouverture).
    takes = verdicts[:8]
    takes_js = json.dumps(
        [{"cls": cls, "t": titre, "x": texte,
          "chip": bool(i == 0 and cls == "mauvais")}
         for i, (sev, cls, titre, texte) in enumerate(takes)],
        ensure_ascii=False).replace("</", "<\\/")
    panneau_verdict = ""
    if takes:
        panneau_verdict = (
            "<div class='panneau verdict'><h2>Le verdict "
            "<span class='n' id='vr-n'></span></h2>"
            "<div id='vrot'><span class='vd-t' id='vr-t'></span>"
            "<span class='vd-x' id='vr-x'></span></div>"
            "<script>(function () {\n"
            "  var T = " + takes_js + ";\n"
            "  var i = Math.floor(Math.random() * T.length);\n"
            "  var b = document.getElementById('vrot');\n"
            "  function m() {\n"
            "    var k = T[i];\n"
            "    var t = document.getElementById('vr-t');\n"
            "    t.innerHTML = k.t + (k.chip ?\n"
            "      \" <span class='chip'>Chantier n\\u00b01</span>\" : '');\n"
            "    t.className = 'vd-t t-' + k.cls;\n"
            "    document.getElementById('vr-x').innerHTML = k.x;\n"
            "    document.getElementById('vr-n').textContent =\n"
            "      '\\u00b7 take ' + (i + 1) + ' / ' + T.length;\n"
            "  }\n"
            "  m();\n"
            "  if (T.length > 1) setInterval(function () {\n"
            "    b.style.opacity = 0;\n"
            "    setTimeout(function () {\n"
            "      i = (i + 1) % T.length; m(); b.style.opacity = 1;\n"
            "    }, 260);\n"
            "  }, 25000);\n"
            "})();</script></div>")
    n_mauvais = sum(1 for _, cls, _, _ in verdicts[:3] if cls == "mauvais")
    tdot = "<span class='tdot'></span>" if n_mauvais else ""

    # Le briefing du jour — le mot du coach, en français -----------------
    brief = briefing_html(rows, agg, rank, campagne, pool, cib)
    mot_panel = ""
    if mot and mot.get("txt"):
        d_aff = mot.get("date", "")
        try:
            d_aff = date.fromisoformat(d_aff).strftime("%d.%m")
        except (TypeError, ValueError):
            pass
        mot_panel = (
            "<div class='panneau briefing'>"
            "<details class='plus'><summary><b>Le mot du coach</b> — "
            f"session du {d_aff}</summary>"
            f"<p class='br' style='white-space:pre-line'>{mot['txt']}</p>"
            f"<p class='note'>"
            + ("Exemple de démonstration" if demo
               else mot.get('modele', 'IA')) + ".</p></details></div>")

    # Audit du protocole (pool auto-détecté) ---------------------------------
    recent20 = rows[-20:]
    statuts = [(r, classer(r["champion"], r["position"], pool, role))
               for r in recent20]
    infractions = [(r["champion"], r["dt"].strftime("%d.%m"))
                   for r, s in statuts if s == "off"]
    autofills = sum(1 for _, s in statuts if s == "autofill")
    pool_txt = (", ".join(sorted(pool["tit"])) or "—")
    situ_txt = (", ".join(sorted(pool["situ"])))
    audit = (f"<p class='note'>Pool détecté — titulaires : <b>{pool_txt}</b>"
             + (f" · situationnels : {situ_txt}" if situ_txt else "")
             + " <span class='n'>(forçable via config.json)</span></p>")
    if infractions:
        audit += ("<p class='alerte'>Hors pool sur les 20 dernières : " +
                  ", ".join(f"{c} ({d})" for c, d in infractions) + "</p>")
    else:
        audit += "<p class='ok'>Pool respecté sur les 20 dernières parties.</p>"
    if autofills:
        audit += (f"<p class='note'>{autofills} partie(s) autofill — "
                  f"pardonnées d'office.</p>")
    vol = ""
    if agg["auj"] > SESSION_MAX:
        vol = (f"<p class='alerte'>{agg['auj']} parties aujourd'hui — "
               f"le protocole dit {SESSION_MAX} max. Pose le clavier.</p>")
    elif agg["auj"]:
        vol = f"<p class='note'>{agg['auj']} partie(s) aujourd'hui — dans le cadre.</p>"

    lignes = []
    for r in reversed(rows[-50:]):
        badge = {"ok": ("titulaire", "b-ok"), "situ": ("situationnel", "b-ok"),
                 "autofill": ("autofill", "b-af"),
                 "off": ("hors pool", "b-off")}[
                     classer(r["champion"], r["position"], pool, role)]
        lignes.append(
            f"<tr class='{'gagne' if r['win'] else 'perdu'}'>"
            f"<td>{r['dt']:%d.%m %H:%M}</td>"
            f"<td class='cell-champ'>{img_champ(r['champion'])}"
            f"<span>{r['champion']}</span></td>"
            f"<td>{'Victoire' if r['win'] else 'Défaite'}</td>"
            f"<td class='mono'>{r['kills']}/{r['deaths']}/{r['assists']}</td>"
            f"<td class='mono'>{fnum(r['cs_min'])}</td>"
            f"<td class='mono'>{fnum(r['kp'])}%</td>"
            f"<td class='mono'>{r['duration'] // 60}:{r['duration'] % 60:02d}</td>"
            f"<td><span class='badge {badge[1]}'>{badge[0]}</span></td>"
            f"<td><button class='aut' type='button' "
            f"data-m='{r['match_id']}'>Autopsier</button></td></tr>")

    bandeau = ("<div class='demo'>Données de démonstration — lance "
               "<span class='mono'>python autopsie.py</span> avec ta clé Riot "
               "pour tes vraies parties.</div>") if demo else ""

    # Topbar, graphe LP et feed — le format « tracker de challenge » -------
    rushc = rush_cfg()
    budget_top = (rushc["budget_weekend"] if date.today().weekday() >= 5
                  else rushc["budget_semaine"])
    tier_col = couleur_rang((rank or {}).get("tier", ""))
    cur_abs = abs_lp((rank or {}).get("tier", ""), (rank or {}).get("rank", ""),
                     (rank or {}).get("leaguePoints", 0)) if rank else None
    rd_top = (campagne or {}).get("rush_depart") or {}
    delta_rush = ""
    if cur_abs is not None and rd_top.get("abs") is not None:
        dr = cur_abs - rd_top["abs"]
        coul_dr = C["teal"] if dr >= 0 else C["blood"]
        delta_rush = (f"<span class='chip2' style='color:{coul_dr};"
                      f"border-color:{coul_dr}55'>"
                      f"{'+' if dr >= 0 else ''}{dr} LP de campagne</span>")
    lp_graph = svg_lp((campagne or {}).get("jours_abs") or {}, rank, campagne)
    feed = feed_html(rows)

    # La scène : les splash arts de TON pool en fond, en fondu lent -------
    vedettes = [c for c, *_ in agg["champs"] if c in pool["tit"]][:3]
    if not vedettes and agg["champs"]:
        vedettes = [agg["champs"][0][0]]
    n_v = max(1, len(vedettes))
    fixe = "animation:none;opacity:.45;" if n_v == 1 else ""
    splashes = "".join(
        f"<div class='splash' style=\"background-image:url('https://ddragon."
        f"leagueoflegends.com/cdn/img/champion/splash/{c}_0.jpg');"
        f"animation-delay:{-i * 7}s;{fixe}\"></div>"
        for i, c in enumerate(vedettes))
    scene = (f"<div class='scene' style='--ncy:{n_v * 7}s'>{splashes}"
             f"<div class='voile'></div></div>")

    # Compagnons de route : le duo, mesuré --------------------------------
    duo_panel = ""
    if duos:
        dl = []
        for c in duos:
            d = c["wr_avec"] - c["wr_sans"]
            col = (C["teal"] if d >= 5 else
                   C["blood"] if d <= -5 else C["fog"])
            dl.append(f"<tr><td>{c['nom']}</td><td>{c['n']}</td>"
                      f"<td style='color:{col}'>{c['wr_avec']}%</td>"
                      f"<td>{c['wr_sans']}%</td>"
                      f"<td class='mono' style='color:{col}'>"
                      f"{'+' if d > 0 else ''}{d}</td></tr>")
        duo_panel = (
            "<div class='panneau' style='margin-bottom:16px'>"
            "<h2>Compagnons de route</h2>"
            "<table><tr><th>Allié récurrent</th><th>Ensemble</th>"
            "<th>WR ensemble</th><th>WR sans</th><th>Écart</th></tr>"
            + "".join(dl) + "</table></div>")

    # Garde-fou : si cette page est ouverte directement depuis le
    # dossier (vieux lanceur qui ouvrait le fichier à chaque démarrage),
    # elle rebondit d'elle-même dans la vraie fenêtre de l'appli.
    port_red = 27315
    try:
        port_red = int((CFG_LIVE.get("ref") or {}).get("port_ui",
                                                       27315) or 27315)
    except Exception:
        pass
    garde_fichier = ("" if demo else
                     "<script>if (location.protocol === 'file:') "
                     f"location.replace('http://127.0.0.1:{port_red}/');"
                     "</script>")
    titre_joueur = html.escape(str(
        (CFG_LIVE.get("ref") or {}).get("riot_id") or "coach perso"))
    return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
{garde_fichier}
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Autopsie — {titre_joueur}</title>
<style>
@import url('https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=Inter:wght@400;600;700&family=JetBrains+Mono:wght@400;600&display=swap');
:root {{ --abyss:{C['abyss']}; --panel:{C['panel']}; --line:{C['line']};
  --bone:{C['bone']}; --fog:{C['fog']}; --gold:{C['gold']}; --teal:{C['teal']};
  --blood:{C['blood']}; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--abyss); color:var(--bone);
  font:14.5px/1.6 Inter, system-ui, "Segoe UI", sans-serif;
  position:relative; }}
.scene {{ position:absolute; inset:0 0 auto 0; height:380px;
  overflow:hidden; z-index:-1; }}
.splash {{ position:absolute; inset:0; background-size:cover;
  background-position:center 18%; opacity:0; filter:saturate(.92);
  animation:cycle var(--ncy, 21s) linear infinite; }}
.voile {{ position:absolute; inset:0; background:
  linear-gradient(180deg, rgba(19,19,34,.52) 0%, rgba(19,19,34,.8) 55%,
    var(--abyss) 96%),
  linear-gradient(90deg, var(--abyss) 0%, transparent 22%,
    transparent 78%, var(--abyss) 100%); }}
@keyframes cycle {{ 0% {{ opacity:0; }} 10% {{ opacity:.5; }}
  30% {{ opacity:.5; }} 43% {{ opacity:0; }} 100% {{ opacity:0; }} }}
@keyframes monte {{ from {{ opacity:0; transform:translateY(10px); }}
  to {{ opacity:1; transform:none; }} }}
@keyframes tracer {{ to {{ stroke-dashoffset:0; }} }}
.topbar {{ position:sticky; top:0; z-index:40; display:flex;
  align-items:center; justify-content:space-between; gap:10px 14px;
  flex-wrap:wrap; padding:11px 22px; background:rgba(19,19,34,.88);
  backdrop-filter:blur(9px); border-bottom:1px solid var(--line); }}
.brand {{ font-family:"Space Grotesk", system-ui, sans-serif; font-weight:700;
  font-size:17px; letter-spacing:.08em; }}
.brand b {{ color:var(--gold); }}
.brand span {{ color:var(--fog); font-weight:400; letter-spacing:.01em;
  font-size:12.5px; margin-left:9px; }}
.chips {{ display:flex; gap:8px; flex-wrap:wrap; align-items:center; }}
.chip2 {{ font:600 12px "JetBrains Mono", monospace; padding:4px 11px;
  border-radius:999px; border:1px solid var(--line); color:var(--fog);
  background:rgba(255,255,255,.02); white-space:nowrap; }}
main {{ max-width:1280px; margin:0 auto; padding:20px 18px 60px; }}
h1 {{ font-family:"Space Grotesk", system-ui, sans-serif; font-weight:700;
  font-size:29px; margin:0; letter-spacing:-.01em; }}
h1 b {{ color:var(--gold); font-weight:500; }}
h2 {{ font:700 11px "Space Grotesk", system-ui, sans-serif;
  text-transform:uppercase; letter-spacing:.2em; color:var(--fog);
  margin:0 0 14px; }}
.poly {{ display:block; width:100%; height:56px; }}
.mono {{ font-family:"JetBrains Mono", Consolas, monospace; }}
.hero {{ display:flex; flex-wrap:wrap; gap:14px 30px; align-items:flex-end;
  justify-content:space-between; margin:4px 0 18px; }}
.rang-big {{ font-family:"Space Grotesk", system-ui, sans-serif;
  font-weight:700; font-size:30px; margin:0; letter-spacing:-.01em; }}
.sous {{ color:var(--fog); margin:6px 0 0; }}
.compte {{ color:var(--fog); margin:4px 0 0; }}
.compte b {{ color:var(--bone); font-weight:600; }}
.tabs {{ display:flex; gap:4px; flex-wrap:wrap; margin:0 0 18px;
  border-bottom:1px solid var(--line); }}
.tab {{ background:none; border:none; border-bottom:2px solid transparent;
  margin-bottom:-1px; color:var(--fog); cursor:pointer; padding:9px 14px 11px;
  font:600 13.5px Inter, system-ui, sans-serif; letter-spacing:.01em; }}
.tab:hover {{ color:var(--bone); }}
.tab-on {{ color:var(--bone); border-bottom-color:var(--gold); }}
.tab:focus-visible {{ outline:2px solid var(--gold); outline-offset:-2px; }}
.tdot {{ display:inline-block; width:7px; height:7px; border-radius:50%;
  background:var(--blood); margin-left:7px; vertical-align:2px; }}
.vue {{ display:none; }}
.vue-on {{ display:block; }}
.vue-on > .panneau, .vue-on > .deux > .panneau, .vue-on > .cols .panneau,
.vue-on > .grille-kpi > .carte {{ animation:monte .38s ease both; }}
.vue-on > *:nth-child(2) {{ animation-delay:.05s; }}
.vue-on > *:nth-child(3) {{ animation-delay:.1s; }}
.vue-on > *:nth-child(4) {{ animation-delay:.15s; }}
.carte, .fd {{ transition:transform .18s ease, border-color .18s ease; }}
.carte:hover {{ transform:translateY(-2px); }}
.fd:hover {{ transform:translateX(3px); }}
.trace {{ stroke-dasharray:1; stroke-dashoffset:1;
  animation:tracer 1.1s .15s ease-out forwards; }}
.cols {{ display:grid; grid-template-columns:minmax(0,1fr) 330px;
  gap:16px; align-items:start; }}
.col-main {{ min-width:0; }}
.col-side {{ min-width:0; }}
@media (max-width: 980px) {{ .cols {{ grid-template-columns:1fr; }} }}
.grille-kpi {{ display:grid;
  grid-template-columns:repeat(auto-fit,minmax(150px,1fr));
  gap:14px; margin-bottom:16px; }}
.carte {{ background:var(--panel); border:1px solid var(--line);
  border-radius:12px; padding:15px 17px; }}
.k-l {{ margin:0; color:var(--fog); font-size:10.5px; text-transform:uppercase;
  letter-spacing:.12em; }}
.k-v {{ margin:5px 0 0; font-family:"JetBrains Mono",monospace; font-size:33px;
  font-weight:600; letter-spacing:-.02em; }}
.k-c {{ margin:4px 0 0; color:var(--fog); font-size:11.5px; }}
.deux {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(300px,1fr));
  gap:16px; margin-bottom:16px; }}
.panneau {{ background:var(--panel); border:1px solid var(--line);
  border-radius:14px; padding:20px 22px; }}
.col-side .panneau {{ padding:16px 16px; }}
svg {{ width:100%; height:auto; display:block; }}
.tick {{ font:10.5px "JetBrains Mono",monospace; fill:var(--fog); }}
.lbl {{ font:11.5px "JetBrains Mono",monospace; }}
.vide, .note {{ color:var(--fog); margin:6px 0; font-size:13px; }}
.ok {{ color:var(--teal); margin:6px 0; }}
.alerte {{ color:var(--blood); margin:6px 0; }}
table {{ width:100%; border-collapse:collapse; font-size:13.5px; }}
th {{ text-align:left; color:var(--fog); font-weight:500; padding:6px 10px;
  border-bottom:1px solid var(--line); }}
td {{ padding:6px 10px; border-bottom:1px solid #232345; }}
tr.gagne td:first-child {{ border-left:3px solid var(--teal); }}
tr.perdu td:first-child {{ border-left:3px solid var(--blood); }}
.cell-champ {{ display:flex; align-items:center; gap:8px; }}
.face {{ width:34px; height:34px; border-radius:8px; flex:none;
  background:#20203a; object-fit:cover; }}
td .face, .cell-champ .face {{ width:26px; height:26px; border-radius:6px; }}
.badge {{ font-size:11px; padding:2px 9px; border-radius:999px;
  border:1px solid var(--line); }}
.b-ok {{ color:var(--teal); border-color:var(--teal); }}
.b-af {{ color:var(--fog); }}
.b-off {{ color:var(--blood); border-color:var(--blood); }}
.mur-champs {{ display:grid; grid-template-columns:repeat(5,1fr); gap:14px; }}
@media (max-width:1100px) {{ .mur-champs {{ grid-template-columns:repeat(3,1fr); }} }}
@media (max-width:640px) {{ .mur-champs {{ grid-template-columns:repeat(2,1fr); }} }}
.cc {{ position:relative; aspect-ratio:3/4; border-radius:10px;
  overflow:hidden; border:1px solid var(--line); background:var(--panel); }}
.cc img {{ position:absolute; inset:0; width:100%; height:100%;
  object-fit:cover; object-position:top; }}
.cc-voile {{ position:absolute; inset:0; background:linear-gradient(180deg,
  rgba(19,19,34,0) 34%, rgba(19,19,34,.9) 76%, #131322 100%); }}
.cc-tit {{ border-color:var(--gold);
  box-shadow:0 0 0 1px var(--gold) inset, 0 10px 30px -18px var(--gold); }}
.cc-chip {{ position:absolute; top:9px; left:9px;
  font:700 9px "Space Grotesk",system-ui,sans-serif; letter-spacing:.14em;
  background:rgba(19,19,34,.82); border:1px solid var(--gold);
  color:var(--gold); padding:3px 7px; border-radius:4px; }}
.cc-bas {{ position:absolute; left:0; right:0; bottom:0;
  padding:10px 12px 12px; }}
.cc-nom {{ font-family:"Space Grotesk",system-ui,sans-serif; font-weight:700;
  font-size:15px; }}
.cc-wr {{ font-family:"JetBrains Mono",Consolas,monospace; font-size:22px;
  font-weight:700; line-height:1.15; }}
.cc-n {{ color:var(--fog); font-size:11.5px; }}
.cc-barre {{ height:3px; background:var(--line); border-radius:2px;
  margin-top:7px; overflow:hidden; }}
.cc-barre i {{ display:block; height:100%; border-radius:2px; }}
.carte {{ text-align:center; }}
.pe {{ text-align:center; margin-bottom:16px; }}
.pe-g {{ display:grid; grid-template-columns:1fr 1.35fr 1fr; gap:14px;
  align-items:stretch; }}
@media (max-width:900px) {{ .pe-g {{ grid-template-columns:1fr; }} }}
.pe-b {{ display:flex; flex-direction:column; align-items:center;
  justify-content:center; padding:10px 6px; }}
.pe-b img {{ height:84px; margin-bottom:6px;
  filter:drop-shadow(0 8px 16px rgba(0,0,0,.5)); }}
.pe-rang {{ margin:0; font:700 17px "Space Grotesk",system-ui,sans-serif; }}
.pe-lp {{ margin:2px 0 0; font-size:22px; font-weight:600; }}
.pe-s {{ margin:2px 0 0; color:var(--fog); font-size:11px;
  text-transform:uppercase; letter-spacing:.14em; }}
.pe-ch {{ position:relative; border-radius:12px; overflow:hidden;
  border:1px solid var(--line); min-height:170px; background:#20203a;
  display:flex; align-items:flex-end; justify-content:center; }}
.pe-art {{ position:absolute; inset:0; width:100%; height:100%;
  object-fit:cover; object-position:center 22%; }}
.pe-voile {{ position:absolute; inset:0; background:linear-gradient(0deg,
  rgba(19,19,34,.94) 8%, rgba(19,19,34,.25) 55%, rgba(19,19,34,.12)); }}
.pe-chin {{ position:relative; padding:12px; width:100%; }}
.pe-chip {{ margin:0; font:700 9px "Space Grotesk",system-ui,sans-serif;
  letter-spacing:.16em; color:var(--gold); }}
.pe-nom {{ margin:1px 0 0; font:700 27px "Space Grotesk",system-ui,
  sans-serif; }}
.pe-wrr {{ margin:2px 0 0; color:var(--bone); font-size:12.5px; }}
.pe-bar {{ height:8px; background:var(--line); border-radius:5px;
  margin-top:14px; overflow:hidden; }}
.pe-bar i {{ display:block; height:100%; border-radius:5px;
  background:linear-gradient(90deg, var(--gold), var(--teal)); }}
.aut {{ background:none; border:1px solid var(--gold); color:var(--gold);
  font:600 10.5px Inter,system-ui,sans-serif; padding:3px 9px;
  border-radius:6px; cursor:pointer; white-space:nowrap; }}
.aut:hover {{ background:rgba(139,123,255,.12); }}
.aut:disabled {{ opacity:.5; cursor:default; }}
.table-roule {{ max-height:520px; overflow:auto; }}
.fd {{ display:flex; align-items:center; gap:10px; padding:8px 10px;
  border-left:3px solid transparent; border-radius:8px; margin:3px 0;
  background:rgba(255,255,255,.016); }}
.fd-g {{ border-left-color:var(--teal); }}
.fd-p {{ border-left-color:var(--blood); }}
.fd-mid {{ min-width:0; display:flex; flex-direction:column; gap:1px; }}
.fd-mid b {{ font-size:13.5px; font-weight:600; }}
.fd-kda {{ color:var(--fog); font-size:11.5px; }}
.fd-fin {{ margin-left:auto; text-align:right; display:flex;
  flex-direction:column; gap:1px; }}
.fd-res {{ font-size:11px; font-weight:700; }}
.fd-g .fd-res {{ color:var(--teal); }}
.fd-p .fd-res {{ color:var(--blood); }}
.fd-t {{ color:var(--fog); font-size:11px; }}
.verdict {{ margin-bottom:16px; border-color:{C['gold']}44; }}
.rush {{ margin-bottom:16px; border-color:{C['teal']}55; }}
.briefing {{ margin-bottom:16px; border-color:{C['gold']}66;
  background:linear-gradient(180deg,#201d3d 0%,var(--panel) 100%); }}
.une {{ font-family:"Space Grotesk", system-ui, sans-serif; font-weight:700;
  font-size:clamp(22px, 3.2vw, 29px); line-height:1.25; margin:2px 0 12px;
  letter-spacing:-.01em; }}
.une b {{ color:var(--gold); font-weight:700; }}
.br {{ margin:8px 0; line-height:1.7; font-size:15.5px; }}
.br b {{ color:var(--gold); font-weight:600; }}
.br-meta {{ color:var(--fog); font-size:13px; margin:4px 0; line-height:1.6; }}
.br-meta b {{ color:var(--bone); font-weight:600; }}
.r-grid {{ display:grid;
  grid-template-columns:repeat(auto-fit,minmax(128px,1fr));
  gap:10px; margin:10px 0 4px; }}
.r-c {{ background:#1d1d35; border:1px solid var(--line); border-radius:10px;
  padding:10px 12px; }}
.r-l {{ margin:0; color:var(--fog); font-size:11.5px; }}
.r-v {{ margin:3px 0 0; font-family:"JetBrains Mono",monospace; font-size:27px;
  font-weight:600; letter-spacing:-.02em; }}
.r-s {{ margin:2px 0 0; color:var(--fog); font-size:11px; }}
.vd {{ margin:0 0 12px; }}
#vrot {{ transition:opacity .25s ease; display:block; min-height:84px; }}
#vrot .vd-x {{ margin-top:7px; }}
details.plus > summary {{ cursor:pointer; color:var(--fog);
  font-size:13px; list-style:none; margin-top:8px; user-select:none; }}
details.plus > summary::-webkit-details-marker {{ display:none; }}
details.plus > summary::before {{ content:"▸ "; color:var(--gold); }}
details.plus[open] > summary::before {{ content:"▾ "; }}
details.plus > summary:hover {{ color:var(--bone); }}
details.plus > summary b {{ color:var(--bone); font-family:"Space Grotesk",
  system-ui,sans-serif; }}
details.vd > summary {{ cursor:pointer; list-style:none;
  user-select:none; }}
details.vd > summary::-webkit-details-marker {{ display:none; }}
details.vd > summary:hover .vd-t {{ filter:brightness(1.18); }}
.vd .vd-x {{ display:block; margin-top:7px; }}
.vd:last-child {{ margin-bottom:4px; }}
.vd-t {{ display:inline-block; font-family:"Space Grotesk", system-ui,
  sans-serif; font-weight:700; font-size:18px; margin-right:10px; }}
.t-bon {{ color:var(--teal); }}
.t-mauvais {{ color:var(--blood); }}
.t-info {{ color:var(--gold); }}
.vd-x {{ display:block; color:var(--bone); font-size:14.5px; line-height:1.7;
  margin-top:4px; max-width:78ch; opacity:.92; }}
.chip {{ font-size:10.5px; letter-spacing:.04em; color:#12101f;
  background:var(--gold); border-radius:999px; padding:2px 9px;
  vertical-align:1px; }}
.carte-outils {{ display:flex; gap:8px; margin:0 0 10px; }}
.seg {{ background:#131322; color:var(--fog); border:1px solid var(--line);
  border-radius:999px; padding:4px 14px; font:12.5px system-ui; cursor:pointer; }}
.seg-on {{ color:var(--gold); border-color:var(--gold); }}
.seg:focus-visible {{ outline:2px solid var(--gold); outline-offset:2px; }}
.demo {{ background:#221a3a; border:1px solid var(--gold); color:#c9bfff;
  border-radius:10px; padding:10px 16px; margin-bottom:18px; }}
footer {{ color:var(--fog); font-size:12.5px; margin-top:26px; }}
@media (prefers-reduced-motion: reduce) {{
  * {{ transition:none !important; animation:none !important; }}
  .splash:first-child {{ opacity:.4; }}
  .trace {{ stroke-dasharray:none; stroke-dashoffset:0; }} }}
</style></head><body>
{scene}
<nav class="topbar">
  <div class="brand">AUTOPSIE<b>.</b><span>{(campagne or {}).get("compte") or "coach de campagne"}</span></div>
  <div class="chips">
    <span class="chip2" style="color:{tier_col};border-color:{tier_col}66;background:{tier_col}18">{rang_txt}</span>
    {delta_rush}
    <span class="chip2">J-{jours_restants}</span>
    <span class="chip2" style="color:{C['teal'] if agg['auj'] <= budget_top else C['blood']}">{agg['auj']}/{budget_top} auj.</span>
  </div>
</nav>
<main>
{bandeau}
<div class="hero">
  <div>
    <h1>La campagne <b>· {ROLES_FR.get(role, role)}</b></h1>
    <p class="sous">Fin de saison dans <b class="mono">{jours_restants} jours</b>{f" · objectif : battre ton record ({peak_txt})" if peak_txt else ""}{f" · départ : {campagne['baseline']['txt']} ({campagne['baseline'].get('date', '')})" if campagne and campagne.get('baseline') else ""}</p>
  </div>
  <div style="text-align:right">
    <p class="rang-big" style="color:{tier_col}">{rang_txt}</p>
    <p class="compte">{saison_txt}</p>
  </div>
</div>

<div class="tabs" role="tablist">
  <button class="tab tab-on" data-vue="jour" type="button">Aujourd'hui{tdot}</button>
  <button class="tab" data-vue="campagne" type="button">La campagne</button>
  <button class="tab" data-vue="parties" type="button">Les parties</button>
  <button class="tab" data-vue="champions" type="button">Champions</button>
</div>

<section class="vue vue-on" id="vue-jour">
{pe_hero(rows, campagne, rank, pool)}

{stats_jour(rows, agg, campagne, cib)}

{panneau_rush(rank, campagne, agg)}

{brief}

{mot_panel}

{panneau_verdict}
</section>

<section class="vue" id="vue-campagne">
{panneau_campagne_stats(rows, campagne, rank, pool)}
<div class="panneau" style="margin-bottom:16px"><h2>La progression — LP jour par jour</h2>
  {lp_graph}</div>

<div class="grille-kpi">
  {kpi("Morts / partie", agg["r20_deaths"], cib["deaths"], inverse=True)}
  {kpi("CS / min", agg["r20_cs"], cib["cs_min"])}
  {kpi("Participation", agg["r20_kp"], cib["kp"], unite="%")}
  {kpi("Winrate", agg["r20_wr"], 55, unite="%")}
</div>

<div class="deux">
  <div class="panneau"><h2>Les morts — la ligne est le contrat</h2>
    {svg_tendance_morts(rows, cib["deaths"])}</div>
  <div class="panneau"><h2>L'horloge — winrate par heure</h2>
    {svg_heures(agg["heures"])}</div>
</div>

{duo_panel}
</section>

<section class="vue" id="vue-parties">
<div class="cols">
<div class="col-main">
<div class="panneau"><h2>Partie par partie</h2>
  <div class="table-roule"><table>
  <tr><th>Quand</th><th>Champion</th><th>Résultat</th><th>K/D/A</th>
  <th>CS/min</th><th>KP</th><th>Durée</th><th>Protocole</th>
  <th></th></tr>
  {''.join(lignes)}</table></div>
  <p class="note">« Autopsier » = l'analyse profonde de la partie —
  le film, les bascules, la carte. Quelques secondes de calcul.</p>
  <p class="note">{agg['n']} parties classées en base · 50 dernières affichées.</p>
</div>
</div>
<aside class="col-side">
<div class="panneau"><h2>Dernières parties</h2>
  {feed}</div>
</aside>
</div>
</section>

<section class="vue" id="vue-champions">
<div class="panneau"><h2>Ton écurie — les plus joués</h2>
{cartes_champions(rows, pool)}
<p class="note">Winrate sur toute ta base · bordure violette = titulaire du
pool · art officiel Riot.</p>
</div>
</section>

{SCRIPT_TABS}
<script>
document.addEventListener("click", function (e) {{
  var b = e.target && e.target.classList
          && e.target.classList.contains("aut") ? e.target : null;
  if (!b) return;
  b.disabled = true; b.textContent = "…";
  fetch("/autopsier?m=" + encodeURIComponent(b.getAttribute("data-m")))
    .catch(function () {{}});
  setTimeout(function () {{
    b.disabled = false; b.textContent = "Autopsier";
  }}, 30000);
}});
</script>

</main></body></html>"""


# ----------------------------------------------------------------------------
# Notifications (toast Windows via PowerShell, repli console ailleurs)
# ----------------------------------------------------------------------------
def toast(titre: str, texte: str):
    print(f"\n[PING] {titre} — {texte}")
    bas = titre.lower()
    if any(k in bas for k in ("stop", "défaite", "couvre-feu", "budget",
                              "clé api")):
        genre = "stop"
    elif any(k in bas for k in ("briefing", "mot pour toi",
                                "compte détecté")):
        genre = "ok"
    else:
        genre = "info"
    _NOTIF_SEQ["n"] += 1
    NOTIFS_UI.append({"id": _NOTIF_SEQ["n"], "titre": titre, "txt": texte,
                      "genre": genre, "t": time.time()})
    del NOTIFS_UI[:-30]
    # La fenêtre de l'appli affiche les alertes elle-même. La bulle
    # Windows ne sert plus que de filet de secours quand la fenêtre
    # est fermée (sinon un STOP raté = des LP perdus).
    if time.time() - DERNIER_POLL["t"] < 30:
        return
    if sys.platform != "win32":
        return
    t1 = titre.replace('"', "'")
    t2 = texte.replace('"', "'")
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "Add-Type -AssemblyName System.Drawing; "
        "$n = New-Object System.Windows.Forms.NotifyIcon; "
        "$n.Icon = [System.Drawing.SystemIcons]::Information; "
        "$n.Visible = $true; "
        f'$n.ShowBalloonTip(9000, "{t1}", "{t2}", '
        "[System.Windows.Forms.ToolTipIcon]::Info); "
        "Start-Sleep -Seconds 9; $n.Dispose()"
    )
    enc = base64.b64encode(ps.encode("utf-16-le")).decode()
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden",
             "-EncodedCommand", enc],
            creationflags=0x08000000)       # CREATE_NO_WINDOW
    except Exception:
        pass


# ----------------------------------------------------------------------------
# Data Dragon : table championId -> nom (officiel Riot, sans clé)
# ----------------------------------------------------------------------------
CHAMP_CACHE = BASE / "champions.json"
META_PATH = BASE / "meta.json"
TIER_LABELS = {"God": "God Tier", "1": "Tier 1", "2": "Tier 2", "3": "Tier 3"}


def charger_meta() -> dict:
    """La meta du patch, embarquée (meta.json, librement éditable)."""
    try:
        return json.loads(META_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def tier_meta(meta, champ):
    """Meilleur tier connu du champion, tous rôles confondus.
    -> (libellé, rôle) ou None."""
    ordre = ["God", "1", "2", "3"]
    best = None
    for role, tiers in (meta.get("tiers") or {}).items():
        for t in ordre:
            if champ in (tiers.get(t) or []):
                if best is None or ordre.index(t) < ordre.index(best[0]):
                    best = (t, role)
                break
    if not best:
        return None
    role_fr = best[1] if best[1] == "ADC" else best[1].lower()
    return (TIER_LABELS.get(best[0], best[0]), role_fr)


def http_json(url: str):
    with urllib.request.urlopen(url, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def charger_champions() -> dict:
    try:
        if CHAMP_CACHE.exists():
            return {int(k): v for k, v in
                    json.loads(CHAMP_CACHE.read_text(encoding="utf-8")).items()}
        version = http_json("https://ddragon.leagueoflegends.com/api/versions.json")[0]
        data = http_json(f"https://ddragon.leagueoflegends.com/cdn/{version}"
                         f"/data/en_US/champion.json")["data"]
        table = {int(c["key"]): c["id"] for c in data.values()}
        CHAMP_CACHE.write_text(json.dumps(table), encoding="utf-8")
        return table
    except Exception:
        return {}


# ----------------------------------------------------------------------------
# Fenêtre unique : un mini-serveur local sert LA page de l'appli, qui
# bascule toute seule entre dashboard, champ select et in-game — façon
# Porofessor. Un seul onglet, ouvert une seule fois.
# ----------------------------------------------------------------------------
VUE_UI = {"nom": "dashboard"}
PAGES_UI = {"dashboard": "autopsie.html", "conseil": "conseil.html",
            "ingame": "ingame.html", "bilan": "bilan.html",
            "review": "review.html",
            "dossier": "dossier.html",
            "demarrage": None,   # pages générées, pas des fichiers
            "reglages": None, "coach": None, "objectif": None}
DEMANDES_UI = {"fin_session": False}   # le bouton « Fin de session »
JOURNAL_UI = []                 # le journal de bord, affiché PAR la fenêtre
SRV_UI = {"port": None, "ouverte": False}
CFG_LIVE = {"ref": None}
ERR_SYNC = {"txt": ""}   # dernière erreur Riot, affichée dans Réglages        # le cfg du moteur, pour les réglages à chaud


def journal(txt):
    """Une ligne de journal : console + fenêtre de l'appli."""
    print(txt)
    JOURNAL_UI.append({"t": time.strftime("%H:%M:%S"),
                       "txt": txt.strip()})
    del JOURNAL_UI[:-200]
NOTIFS_UI = []                 # les alertes, affichées PAR la fenêtre
_NOTIF_SEQ = {"n": 0}
DERNIER_POLL = {"t": 0.0}      # dernier signe de vie de la fenêtre


def definir_vue(nom):
    VUE_UI["nom"] = nom if nom in PAGES_UI else "dashboard"


PAGE_DEMARRAGE = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Démarrage — Autopsie</title>
<style>
:root { --abyss:#131322; --panel:#1a1a2e; --line:#2b2b4a;
  --bone:#f0eef8; --fog:#8d8aa8; --gold:#8b7bff; --teal:#3ddfa8; }
body { margin:0; background:var(--abyss); color:var(--bone);
  font:14px/1.5 system-ui,sans-serif; min-height:100vh; display:flex;
  align-items:center; justify-content:center; }
.boite { width:min(640px, 92vw); }
h1 { font:700 30px "Space Grotesk",system-ui,sans-serif;
  letter-spacing:.04em; margin:0 0 4px; text-align:center; }
h1 b { color:var(--gold); }
.sous { text-align:center; color:var(--fog); font-size:12.5px;
  margin:0 0 18px; letter-spacing:.12em; text-transform:uppercase; }
.pulse { display:inline-block; width:9px; height:9px; border-radius:50%;
  background:var(--gold); margin-right:8px; animation:pp 1.1s infinite; }
@keyframes pp { 0%,100% { opacity:.25; } 50% { opacity:1; } }
#log { background:var(--panel); border:1px solid var(--line);
  border-radius:12px; padding:14px 16px; max-height:46vh;
  overflow-y:auto; font:12px "JetBrains Mono",Consolas,monospace; }
#log p { margin:3px 0; color:var(--fog); }
#log p:last-child { color:var(--bone); }
#log .t { color:#4d4a6a; margin-right:8px; }
.note { text-align:center; color:var(--fog); font-size:11.5px;
  margin-top:12px; }
</style></head><body><div class="boite">
<h1>AUTOPSIE<b>.</b></h1>
<p class="sous"><span class="pulse"></span>le moteur démarre</p>
<div id="log"><p>…</p></div>
<p class="note">Tout se passe ici — la console reste réduite, tu n'as
jamais besoin de la lire. Le dashboard s'ouvrira tout seul.</p>
<script>
function maj() {
  fetch("/journal").then(function (r) { return r.json(); })
  .then(function (l) {
    var d = document.getElementById("log");
    d.innerHTML = l.map(function (x) {
      return "<p><span class='t'>" + x.t + "</span>" +
        x.txt.replace(/&/g, "&amp;").replace(/</g, "&lt;") + "</p>";
    }).join("") || "<p>…</p>";
    d.scrollTop = d.scrollHeight;
  }).catch(function () {});
}
setInterval(maj, 800); maj();
</script>
</div></body></html>"""


SHELL_UI = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AUTOPSIE</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'><rect width='32' height='32' rx='7' fill='%23131322'/><path d='M6 25 L16 6 L26 25 Z' fill='%238b7bff'/><path d='M11.5 25 L16 16.5 L20.5 25 Z' fill='%23131322'/></svg>">
<style>
:root { --abyss:#131322; --panel:#1a1a2e; --line:#2b2b4a; --bone:#f0eef8;
  --fog:#8d8aa8; --gold:#8b7bff; --teal:#3ddfa8; --blood:#ff5d73; }
html,body { margin:0; height:100%; background:var(--abyss); }
#barre { height:38px; display:flex; align-items:center; gap:14px;
  padding:0 14px; background:var(--panel);
  border-bottom:1px solid var(--line);
  font:13px system-ui,sans-serif; color:var(--bone); }
#brand { font:700 14px "Space Grotesk",system-ui,sans-serif;
  letter-spacing:.06em; cursor:pointer; user-select:none; }
#brand b { color:var(--gold); }
.dot { width:8px; height:8px; border-radius:50%; background:var(--fog);
  display:inline-block; margin-right:7px; }
.dot.conseil { background:var(--gold); }
.dot.ingame { background:var(--teal); }
.dot.bilan { background:var(--blood); }
#pill { color:var(--fog); letter-spacing:.04em; }
#cha, #dos, #reg { background:none; border:1px solid var(--line);
  color:var(--fog); border-radius:7px; font-size:14px; padding:3px 9px;
  cursor:pointer; }
#cha { margin-left:auto; }
#dos, #reg { margin-left:10px; }
#cha:hover, #dos:hover, #reg:hover { color:var(--bone);
  border-color:var(--gold); }
#cpt { margin-left:10px; background:var(--abyss); color:var(--bone);
  border:1px solid var(--line); border-radius:7px;
  font:600 11px system-ui,sans-serif; padding:4px 8px;
  max-width:210px; cursor:pointer; }
#cpt:hover { border-color:var(--gold); }
#fin { margin-left:10px; background:none; border:1px solid var(--blood);
  color:var(--blood); font:600 11px system-ui,sans-serif;
  letter-spacing:.08em; padding:5px 11px; border-radius:7px;
  cursor:pointer; }
#fin:hover { background:rgba(255,93,115,.12); }
#fin:disabled { opacity:.5; cursor:default; }
#cadre { border:0; width:100%; height:calc(100% - 39px); display:block;
  background:var(--abyss); }
#toasts { position:fixed; top:46px; right:12px; width:330px; z-index:50;
  display:flex; flex-direction:column; gap:8px; pointer-events:none; }
.tst { background:var(--panel); border:1px solid var(--line);
  border-left:3px solid var(--gold); border-radius:10px;
  padding:10px 30px 11px 13px; position:relative; pointer-events:auto;
  box-shadow:0 14px 34px -14px rgba(0,0,0,.65);
  animation:tin .25s ease; font:13px/1.45 system-ui,sans-serif;
  color:var(--bone); }
.tst.ok { border-left-color:var(--teal); }
.tst.stop { border-left-color:var(--blood); }
.tst b { display:block; font-size:13px; margin-bottom:2px; }
.tst p { margin:0; color:var(--fog); font-size:12px; }
.tst .x { position:absolute; top:6px; right:9px; cursor:pointer;
  color:var(--fog); font-size:14px; }
.tst .x:hover { color:var(--bone); }
.tst.fade { opacity:0; transform:translateX(12px);
  transition:all .4s ease; }
@keyframes tin { from { opacity:0; transform:translateX(16px); }
  to { opacity:1; transform:none; } }
</style></head><body>
<div id="barre">
  <span id="brand" title="Revenir au dashboard">AUTOPSIE<b>.</b></span>
  <span><span class="dot" id="dot"></span><span id="pill">…</span></span>
  <button id="cha" type="button" title="Parler au coach — il connaît
ton dossier">💬</button>
  <button id="dos" type="button" title="Le dossier du joueur — ton
profil, tes chantiers, ton programme">📋</button>
  <button id="reg" type="button" title="Réglages — tout se
règle ici, plus jamais dans config.json">⚙</button>
  <select id="cpt" title="Choisir le compte affiché (le moteur, lui,
suit toujours le compte connecté dans le client)">
    <option value="auto">● en direct</option>
  </select>
  <button id="fin" type="button"
    title="Clore la session : le coach analyse toutes tes parties du jour">
    Fin de session</button>
</div>
<iframe id="cadre" src="/page/dashboard"></iframe>
<div id="toasts"></div>
<script>
var vue = "dashboard", rev = 0, manuel = false, vus = {};
function enleve(d) {
  if (!d.parentNode) return;
  d.className += " fade";
  setTimeout(function () {
    if (d.parentNode) d.parentNode.removeChild(d);
  }, 450);
}
function montre(n) {
  if (vus[n.id]) return;
  vus[n.id] = 1;
  if (Date.now() / 1000 - n.t > 120) return;  // reliquats d'avant
  var d = document.createElement("div");
  d.className = "tst " + (n.genre || "info");
  var x = document.createElement("span");
  x.className = "x"; x.textContent = "✕";
  x.onclick = function () { enleve(d); };
  var b = document.createElement("b"); b.textContent = n.titre;
  var p = document.createElement("p"); p.textContent = n.txt;
  d.appendChild(x); d.appendChild(b); d.appendChild(p);
  document.getElementById("toasts").appendChild(d);
  if (n.genre !== "stop") setTimeout(function () { enleve(d); }, 9000);
}
var libs = { dashboard: "En veille — dashboard",
             conseil: "CHAMP SELECT", ingame: "EN PARTIE",
             bilan: "BILAN DE SESSION",
             review: "AUTOPSIE PROFONDE",
             demarrage: "DÉMARRAGE…", reglages: "RÉGLAGES",
             dossier: "LE DOSSIER", coach: "LE COACH",
             objectif: "TON OBJECTIF" };
document.getElementById("fin").onclick = function () {
  var b = this;
  b.disabled = true; b.textContent = "Bilan en cours…";
  fetch("/fin-session").catch(function () {});
  setTimeout(function () {
    b.disabled = false; b.textContent = "Fin de session";
  }, 25000);
};
function chargeComptes() {
  fetch("/comptes").then(function (r) { return r.json(); })
  .then(function (l) {
    var s = document.getElementById("cpt");
    var cur = s.value;
    while (s.options.length > 1) s.remove(1);
    l.forEach(function (c) {
      var o = document.createElement("option");
      o.value = c.db;
      o.textContent = (c.actif ? "▶ " : "") + c.nom;
      s.appendChild(o);
    });
    for (var i = 0; i < s.options.length; i++) {
      if (s.options[i].value === cur) { s.value = cur; break; }
    }
  }).catch(function () {});
}
chargeComptes();
setInterval(chargeComptes, 60000);
document.getElementById("reg").onclick = function () {
  manuel = true;
  document.getElementById("cadre").src = "/page/reglages";
};
document.getElementById("dos").onclick = function () {
  manuel = true;
  document.getElementById("cadre").src = "/page/dossier";
};
document.getElementById("cha").onclick = function () {
  manuel = true;
  document.getElementById("cadre").src = "/page/coach";
};
document.getElementById("cpt").onchange = function () {
  if (this.value === "auto") {
    manuel = false;
    document.getElementById("cadre").src =
      "/page/" + vue + "?r=" + rev;
  } else {
    manuel = true;
    document.getElementById("cadre").src =
      "/page/compte?db=" + encodeURIComponent(this.value);
  }
};
function tic() {
  fetch("/etat").then(function (r) { return r.json(); })
  .then(function (e) {
    document.getElementById("pill").textContent = libs[e.vue] || e.vue;
    document.getElementById("dot").className = "dot " + e.vue;
    (e.notifs || []).forEach(montre);
    var change = e.vue !== vue;
    var rafra = (e.vue === "dashboard" || e.vue === "review")
                && e.rev !== rev;
    if (change) {
      manuel = false;
      document.getElementById("cpt").value = "auto";
    }
    if (!manuel && (change || rafra)) {
      document.getElementById("cadre").src =
        "/page/" + e.vue + "?r=" + e.rev;
    }
    vue = e.vue; rev = e.rev;
  }).catch(function () {});
}
document.getElementById("brand").onclick = function () {
  manuel = (vue !== "dashboard");
  document.getElementById("cadre").src = "/page/dashboard?r=" + Date.now();
};
setInterval(tic, 2500); tic();
</script></body></html>"""


# Mise à jour DOUCE des pages live : on va chercher la page fraîche en
# arrière-plan et on ne remplace le rendu QUE si data-rev a changé.
# Fini le meta-refresh qui fait clignoter toute la fenêtre.
SCRIPT_DOUX = """<script>
(function () {
  function tic() {
    fetch(location.href, {cache: "no-store"}).then(function (r) {
      return r.text();
    }).then(function (t) {
      var doc = new DOMParser().parseFromString(t, "text/html");
      var neuf = doc.body.getAttribute("data-rev") || "";
      if (neuf && neuf !== document.body.getAttribute("data-rev")) {
        var y = window.scrollY;
        document.body.replaceWith(doc.body);
        window.scrollTo(0, y);
      }
    }).catch(function () {});
  }
  setInterval(tic, @MS@);
})();
</script>"""


def ouvrir_fenetre_app(url):
    """Ouvre l'appli dans une VRAIE fenêtre (mode app d'Edge/Chrome :
    pas de barre d'adresse, pas d'onglets, sa propre entrée dans la
    barre des tâches). Repli : onglet de navigateur classique."""
    try:
        import os
        import shutil
        cands = []
        for ev in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base_ = os.environ.get(ev)
            if base_:
                cands += [
                    Path(base_) / "Microsoft" / "Edge" / "Application"
                    / "msedge.exe",
                    Path(base_) / "Google" / "Chrome" / "Application"
                    / "chrome.exe",
                ]
        la = os.environ.get("LOCALAPPDATA")
        if la:
            cands += [
                Path(la) / "BraveSoftware" / "Brave-Browser"
                / "Application" / "brave.exe",
                Path(la) / "Programs" / "Opera GX" / "opera.exe",
                Path(la) / "Programs" / "Opera" / "opera.exe",
            ]
        for ev in ("PROGRAMFILES", "PROGRAMFILES(X86)"):
            base_ = os.environ.get(ev)
            if base_:
                cands.append(Path(base_) / "BraveSoftware"
                             / "Brave-Browser" / "Application"
                             / "brave.exe")
        for n in ("msedge", "chrome", "brave", "opera",
                  "msedge.exe", "chrome.exe"):
            w = shutil.which(n)
            if w:
                cands.append(Path(w))
        for c in cands:
            try:
                if c.exists():
                    subprocess.Popen(
                        [str(c), f"--app={url}",
                         "--window-size=1310,920"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
                    journal(f"Fenêtre de l'appli ouverte ({c.name}).")
                    return "app"
            except Exception:
                continue
    except Exception:
        pass
    journal("Pas de navigateur compatible trouvé — j'ouvre l'appli dans "
            "un onglet classique.")
    webbrowser.open(url)
    return "onglet"


def reduire_console():
    """Réduit la console dans la barre des tâches (Windows) : la fenêtre
    de l'appli prend le devant, le moteur tourne derrière."""
    try:
        import ctypes
        h = ctypes.windll.kernel32.GetConsoleWindow()
        if h:
            ctypes.windll.user32.ShowWindow(h, 6)    # SW_MINIMIZE
    except Exception:
        pass


PROMPT_CHAT = (
    "Tu es LE COACH — le coach personnel de League of Legends intégré "
    "à AUTOPSIE, l'appli du joueur. Tu discutes avec lui comme un vrai "
    "coach : français, tutoiement, direct, chaleureux, zéro blabla. Tu "
    "as son dossier chiffré sous les yeux (ci-dessous) : appuie-toi "
    "sur SES chiffres dès que c'est pertinent, cite-les. Réponds court "
    "(moins de 150 mots) sauf si on te demande une analyse détaillée. "
    "Draft, macro, micro, mental, plan de session : tout ça est ton "
    "terrain. Tu ne donnes jamais de conseil de triche, de script ou "
    "d'outil interdit par Riot. Si la question sort du jeu, réponds "
    "en une phrase et ramène au coaching.")


COACH_FIL = {"msgs": None, "occupe": False}


def coach_fil():
    if COACH_FIL["msgs"] is None:
        try:
            COACH_FIL["msgs"] = json.loads(
                (BASE / "coach-fil.json").read_text(encoding="utf-8"))
        except Exception:
            COACH_FIL["msgs"] = []
    return COACH_FIL["msgs"]


def coach_fil_sauver():
    try:
        (BASE / "coach-fil.json").write_text(
            json.dumps(COACH_FIL["msgs"][-80:], ensure_ascii=False),
            encoding="utf-8")
    except Exception:
        pass


def coach_contexte(cfg):
    """Le dossier compact du joueur, injecté à chaque message pour que
    le coach parle de LUI, pas en général."""
    lignes = [f"Joueur : {cfg.get('riot_id', '?')}#"
              f"{cfg.get('tag_line', '?')}"]
    try:
        conn = db_connect()
        p = construire_profil(conn, cfg)
        rows = fetch_rows(conn)
        conn.close()
        rk = p["rank"] or {}
        if rk:
            lignes.append(f"Rang : {rk.get('tier')} {rk.get('rank')} "
                          f"{rk.get('leaguePoints', 0)} LP "
                          f"({rk.get('wins')}V/{rk.get('losses')}D)")
        agg = p["agg"]
        v_, d_ = int(rk.get("wins") or 0), int(rk.get("losses") or 0)
        if v_ + d_ > 0:
            lignes.append(f"Saison classée : {v_}V/{d_}D "
                          f"({round(100 * v_ / (v_ + d_))} %) sur "
                          f"{v_ + d_} parties")
        lignes.append(f"Forme récente : {agg.get('r20_wr')} % sur les "
                      f"20 dernières · base analysée en détail : "
                      f"{agg.get('n')} parties ({agg.get('wr')} %) · "
                      f"rôle {agg.get('role')}")
        o = p["objectif"]
        lignes.append(f"Objectif : {o['mots'] or '(non précisé)'} → cap "
                      f"{o['tier']}" + (f", {o['restants']} LP restants, "
                                        f"{o['par_jour']} LP/j d'ici "
                                        f"{o['fin']}"
                                        if o.get("restants") else ""))
        lignes.append("Pool : " + ", ".join(sorted(p["pool"].get("tit")
                                                   or [])))
        if p["lacunes"]:
            lignes.append("Chantiers : " + " | ".join(
                f"{t} ({x})" for t, x in p["lacunes"][:3]))
        r = p["rush"]
        lignes.append(f"Règles : stop à 2 défaites de suite · couvre-feu "
                      f"{r.get('couvre_feu') or '—'} · budget "
                      f"{r.get('budget_semaine')}/j sem, "
                      f"{r.get('budget_weekend')} we")
        dern = rows[-5:]
        if dern:
            lignes.append("5 dernières parties : " + " · ".join(
                f"{x['champion']} {'V' if x['win'] else 'D'} "
                f"{x['kills']}/{x['deaths']}/{x['assists']}"
                for x in dern))
        lignes.append(f"Aujourd'hui : {agg.get('auj', 0)} partie(s) "
                      f"jouée(s). Date : {date.today()} · saison finie "
                      f"le {FIN_DE_SAISON}.")
    except Exception as e_:
        lignes.append(f"(dossier momentanément illisible : {e_})")
    return "\n".join(lignes)


def claude_chat(cfg, systeme, messages):
    """Appel conversationnel à l'API Anthropic (fil complet)."""
    key = (cfg.get("claude_api_key") or "").strip()
    if not key:
        raise RuntimeError("pas de clé")
    corps = json.dumps({
        "model": cfg.get("claude_model", "claude-haiku-4-5"),
        "max_tokens": 600,
        "system": systeme,
        "messages": messages,
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=corps,
        headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                 "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        rep = json.loads(resp.read().decode("utf-8"))
    txt = "".join(b.get("text", "") for b in rep.get("content", []))
    if not txt.strip():
        raise RuntimeError("réponse vide")
    return txt.strip()


def coach_repondre(question, cfg):
    """Un tour de conversation : contexte frais + fil récent → réponse.
    Rend (ok, texte)."""
    if not (cfg.get("claude_api_key") or "").strip():
        return (False, "Pas de clé Claude configurée — ouvre ⚙ Réglages "
                       "→ Les clés, colle ta clé sk-ant-…, Enregistre, "
                       "et reviens me parler.")
    fil = coach_fil()
    fil.append({"role": "user", "txt": question,
                "t": time.strftime("%H:%M")})
    msgs = [{"role": "user" if m["role"] == "user" else "assistant",
             "content": m["txt"]} for m in fil[-12:]]
    systeme = (PROMPT_CHAT + "\n\nLE DOSSIER DU JOUEUR, à jour :\n"
               + coach_contexte(cfg))
    try:
        rep = claude_chat(cfg, systeme, msgs)
    except Exception as e_:
        fil.pop()
        return (False, f"Le coach n'a pas pu répondre ({e_}). Vérifie "
                       f"la clé Claude dans ⚙, puis réessaie.")
    fil.append({"role": "coach", "txt": rep,
                "t": time.strftime("%H:%M")})
    del fil[:-80]
    coach_fil_sauver()
    return (True, rep)


def page_objectif(cfg=None):
    """LA première question : ton objectif, dans tes mots. Posée dans
    la fenêtre au démarrage tant qu'elle n'a pas de réponse."""
    if not isinstance(cfg, dict):
        cfg = CFG_LIVE.get("ref") or {}
    e = html.escape
    nom = e(str(cfg.get("riot_id") or "toi"))
    return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ton objectif — Autopsie</title>
<style>
:root {{ --abyss:#131322; --panel:#1a1a2e; --line:#2b2b4a;
  --bone:#f0eef8; --fog:#8d8aa8; --gold:#8b7bff; --teal:#3ddfa8; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--abyss); color:var(--bone);
  font:15px/1.6 system-ui,sans-serif; min-height:96vh; display:flex;
  align-items:center; justify-content:center; padding:20px; }}
main {{ max-width:600px; width:100%; }}
h1 {{ font:700 30px "Space Grotesk",system-ui; margin:0 0 6px; }}
h1 b {{ color:var(--gold); }}
.sst {{ color:var(--fog); margin:0 0 22px; }}
textarea {{ width:100%; background:#101024; color:var(--bone);
  border:1px solid var(--line); border-radius:12px; padding:14px 16px;
  font:16px system-ui; height:96px; resize:none; }}
textarea:focus {{ outline:none; border-color:var(--gold); }}
.ex {{ color:var(--fog); font-size:12.5px; margin:10px 0 18px; }}
.ex b {{ color:var(--bone); font-weight:600; }}
button {{ width:100%; background:var(--gold); color:#131322; border:0;
  border-radius:11px; padding:15px; font:700 15px system-ui;
  cursor:pointer; }}
button:hover {{ filter:brightness(1.1); }}
.pass {{ display:block; text-align:center; color:var(--fog);
  font-size:12px; margin-top:12px; cursor:pointer;
  text-decoration:underline; }}
</style></head><body><main>
<h1>C'est quoi, ton objectif<b> ?</b></h1>
<p class="sst">Dis-le avec tes mots, {nom} — tout ton programme va se
construire autour : le cap, le rythme de LP, les créneaux, le dossier.</p>
<form method="post" action="/objectif">
<textarea name="obj" maxlength="200" autofocus placeholder="Écris-le
comme tu le penses…"></textarea>
<p class="ex">Par exemple : <b>« Atteindre Diamant avant la fin de la
saison »</b> · <b>« Remonter Émeraude en jouant propre »</b> ·
<b>« Arrêter de tilt et finir Platine »</b></p>
<button type="submit">C'est parti →</button>
<span class="pass" onclick="document.querySelector('textarea').value=
'le palier au-dessus de mon rang';document.forms[0].submit()">Je ne
sais pas encore — vise le palier au-dessus de mon rang</span>
</form>
</main></body></html>"""


def _poster_objectif(brut):
    """Enregistre l'objectif réel : disque + moteur, et en déduit le
    palier visé quand il est nommé."""
    q = urllib.parse.parse_qs(brut, keep_blank_values=True)
    obj = (q.get("obj") or [""])[0].strip()[:200]
    if not obj:
        return False
    try:
        d = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    d["objectif_reel"] = obj
    r = d.get("rush") or {}
    bas = obj.lower()
    if (r.get("objectif") or "").upper() not in TIERS:
        for cle_, t_ in PALIERS_SAISIE.items():
            if cle_ in bas:
                r["objectif"] = t_
                break
    if not (r.get("mot_d_ordre") or "").strip():
        r["mot_d_ordre"] = obj[:90]
    r.setdefault("actif", True)
    d["rush"] = r
    CONFIG_PATH.write_text(json.dumps(d, indent=2, ensure_ascii=False),
                           encoding="utf-8")
    vif = CFG_LIVE.get("ref")
    if isinstance(vif, dict):
        vif["objectif_reel"] = obj
        vif["rush"] = r
    journal(f"Objectif du joueur : « {obj} » — le programme se "
            f"construit autour.")
    return True


def page_coach(cfg=None):
    """La page de conversation avec le coach, dans la fenêtre."""
    if not isinstance(cfg, dict):
        cfg = CFG_LIVE.get("ref")
    if not isinstance(cfg, dict):
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
    e = html.escape
    a_cle = bool((cfg.get("claude_api_key") or "").strip())
    bulles = "".join(
        f"<div class='b {'moi' if m['role'] == 'user' else 'co'}'>"
        f"<span class='qui'>{'Toi' if m['role'] == 'user' else 'Le coach'}"
        f" · {e(str(m.get('t', '')))}</span>{e(m['txt'])}</div>"
        for m in coach_fil()[-40:])
    sans_cle = ("" if a_cle else
                "<div class='avert'>Le coach parle quand une clé Claude "
                "est en place : ⚙ Réglages → Les clés → colle ta clé "
                "sk-ant-… → Enregistrer. Puis reviens ici.</div>")
    return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Le coach — Autopsie</title>
<style>
:root {{ --abyss:#131322; --panel:#1a1a2e; --line:#2b2b4a;
  --bone:#f0eef8; --fog:#8d8aa8; --gold:#8b7bff; --teal:#3ddfa8; }}
* {{ box-sizing:border-box; }}
html, body {{ height:100%; }}
body {{ margin:0; background:var(--abyss); color:var(--bone);
  font:14px/1.55 system-ui,sans-serif; display:flex;
  flex-direction:column; }}
header {{ padding:18px 22px 10px; }}
h1 {{ font:700 22px "Space Grotesk",system-ui; margin:0; }}
h1 b {{ color:var(--gold); }}
.sst {{ color:var(--fog); font-size:12px; margin:2px 0 0; }}
#fil {{ flex:1; overflow-y:auto; padding:10px 22px; }}
.b {{ max-width:76%; border:1px solid var(--line); border-radius:13px;
  padding:10px 14px; margin:0 0 10px; white-space:pre-wrap; }}
.b .qui {{ display:block; font-size:10.5px; color:var(--fog);
  text-transform:uppercase; letter-spacing:.12em; margin-bottom:4px; }}
.b.co {{ background:var(--panel); margin-right:auto; }}
.b.moi {{ background:#241c45; border-color:#4b3f8f; margin-left:auto; }}
.b.attente {{ color:var(--fog); font-style:italic; }}
.avert {{ background:#241c45; border:1px solid #4b3f8f; color:#c9bfff;
  border-radius:11px; padding:12px 14px; margin:0 0 10px;
  font-size:13px; }}
form {{ display:flex; gap:10px; padding:12px 22px 18px; }}
textarea {{ flex:1; background:#101024; color:var(--bone);
  border:1px solid var(--line); border-radius:11px; padding:11px 13px;
  font:14px system-ui; resize:none; height:52px; }}
textarea:focus {{ outline:none; border-color:var(--gold); }}
#env {{ background:var(--gold); color:#131322; border:0;
  border-radius:11px; padding:0 22px; font:700 14px system-ui;
  cursor:pointer; }}
#env:disabled {{ opacity:.5; cursor:wait; }}
</style></head><body>
<header><h1>Le coach<b>.</b></h1>
<p class="sst">Il connaît ton dossier : rang, pool, chantiers, règles
du rush. Pose ta question comme à un coach humain.</p></header>
<div id="fil">{sans_cle}{bulles or
    "<div class='b co'><span class='qui'>Le coach</span>Je suis là. " +
    "Draft, macro, mental, plan de session — qu'est-ce qu'on " +
    "travaille ?</div>"}</div>
<form id="f">
<textarea id="q" placeholder="Ta question… (Entrée pour envoyer)"
 maxlength="1500"></textarea>
<button id="env" type="submit">Envoyer</button>
</form>
<script>
var fil = document.getElementById("fil");
var q = document.getElementById("q");
var env = document.getElementById("env");
fil.scrollTop = fil.scrollHeight;
function bulle(cls, qui, txt) {{
  var d = document.createElement("div");
  d.className = "b " + cls;
  var s = document.createElement("span");
  s.className = "qui"; s.textContent = qui;
  d.appendChild(s);
  d.appendChild(document.createTextNode(txt));
  fil.appendChild(d);
  fil.scrollTop = fil.scrollHeight;
  return d;
}}
function envoyer() {{
  var t = q.value.trim();
  if (!t || env.disabled) return;
  q.value = "";
  bulle("moi", "Toi", t);
  var att = bulle("co attente", "Le coach", "… il regarde ton dossier");
  env.disabled = true;
  fetch("/coach", {{ method: "POST",
    headers: {{ "Content-Type": "application/x-www-form-urlencoded" }},
    body: "q=" + encodeURIComponent(t) }})
  .then(function (r) {{ return r.json(); }})
  .then(function (j) {{
    att.remove();
    bulle("co", "Le coach", j.txt || "…");
    env.disabled = false; q.focus();
  }})
  .catch(function () {{
    att.remove();
    bulle("co", "Le coach", "(connexion perdue — réessaie)");
    env.disabled = false;
  }});
}}
document.getElementById("f").onsubmit = function (ev) {{
  ev.preventDefault(); envoyer();
}};
q.addEventListener("keydown", function (ev) {{
  if (ev.key === "Enter" && !ev.shiftKey) {{
    ev.preventDefault(); envoyer();
  }}
}});
q.focus();
</script></body></html>"""


PROMPT_DOSSIER = (
    "Tu es un coach d'élite de League of Legends. Un joueur vient "
    "d'installer AUTOPSIE, son coach personnel. Tu reçois son dossier "
    "chiffré : rang, winrate, rôle, pool, horaires, forces, lacunes, et "
    "son objectif écrit avec ses mots. Rédige son DOSSIER D'ARRIVÉE en "
    "français, tutoiement, direct et chaleureux comme un vrai coach qui "
    "accueille un nouveau joueur : 1) deux phrases qui résument qui il "
    "est comme joueur (rang, rôle, style visible dans les chiffres) ; "
    "2) ce sur quoi il peut s'appuyer ; 3) les deux chantiers "
    "prioritaires, concrets, tirés des chiffres ; 4) le programme vers "
    "SON objectif : rythme LP/jour réaliste, créneaux où il gagne, "
    "couvre-feu. Cite les chiffres. Pas de blabla générique, pas de "
    "listes à puces : un texte fluide de 220 mots maximum.")


def construire_profil(conn, cfg):
    """Lit le compte (déjà synchronisé) et calcule le profil complet :
    rôle, pool, forces, lacunes, horaires, couvre-feu conseillé,
    objectif + rythme. Tout vient de SES parties."""
    rows = fetch_rows(conn)
    rank = meta_get(conn, "rank")
    agg = aggregats(rows) if rows else {"n": 0, "wr": 0, "role": "?",
                                        "heures": [], "champs": []}
    pool = pool_auto(rows)
    tier = (rank or {}).get("tier", "")
    cib = cibles_pour(agg.get("role", "ADC"), tier or "EMERALD")

    # Forces / lacunes : le même juge que le dashboard
    forces, lacunes = [], []
    try:
        for sev, cls, titre, texte in sorted(
                verdict_coach(rows, agg, pool, cib, rank),
                key=lambda x: -x[0]):
            if cls == "mauvais" and len(lacunes) < 4:
                lacunes.append((titre, texte))
            elif cls == "bon" and len(forces) < 3:
                forces.append((titre, texte))
    except Exception:
        pass

    # Horaires : où il gagne, où il fond — et couvre-feu conseillé
    heures = agg.get("heures") or []
    bons = sorted([h for h in heures if h[2] >= 5 and h[1] >= 52],
                  key=lambda h: (-h[1], -h[2]))[:3]
    wr_glob = agg.get("wr", 50)
    cf_conseil, pire_nuit = "", None
    for h0 in (21, 22, 23, 0):
        tard = [r for r in rows if (r["hour"] >= h0 if h0 >= 12
                                    else r["hour"] < 3)]
        if len(tard) >= 8:
            wrt = round(100 * sum(1 for r in tard if r["win"]) / len(tard))
            if wrt <= wr_glob - 7:
                cf_conseil = f"{h0:02d}:00"
                pire_nuit = (h0, wrt, len(tard))
                break
    if not cf_conseil:
        cf_conseil = "23:00"

    # Objectif : ses mots d'abord, sinon le palier au-dessus
    r = {**RUSH_DEFAUT, **(cfg.get("rush") or {})}
    mots = (cfg.get("objectif_reel") or "").strip()
    obj = (r.get("objectif") or "").upper()
    if obj not in TIERS and mots:
        bas = mots.lower()
        for cle_, t_ in PALIERS_SAISIE.items():
            if cle_ in bas:
                obj = t_
                break
    if obj not in TIERS:
        obj = (TIERS[min(TIERS.index(tier) + 1, 9)]
               if tier in TIERS else "")
    restants = par_jour = None
    try:
        fin = date.fromisoformat(str(r.get("fin") or FIN_DE_SAISON))
    except Exception:
        fin = FIN_DE_SAISON
    jours = max(0, (fin - date.today()).days)
    if obj and tier:
        ici = abs_lp(tier, (rank or {}).get("rank", ""),
                     int((rank or {}).get("leaguePoints", 0) or 0))
        but = abs_lp(obj, "IV", 0)
        if ici is not None and but is not None and but > ici:
            restants = but - ici
            if jours > 0:
                par_jour = round(restants / jours, 1)

    # Les VRAIS totaux de saison viennent du rang (V+D classées) —
    # la base locale, elle, n'est que la loupe sur les dernières parties.
    saison = None
    try:
        v_, d_ = int((rank or {}).get("wins") or 0), \
            int((rank or {}).get("losses") or 0)
        if v_ + d_ > 0:
            saison = {"v": v_, "d": d_, "n": v_ + d_,
                      "wr": round(100 * v_ / (v_ + d_))}
    except Exception:
        pass
    return {"rows": len(rows), "saison": saison,
            "rank": rank, "agg": agg, "pool": pool,
            "forces": forces, "lacunes": lacunes, "bons": bons,
            "cf_conseil": cf_conseil, "pire_nuit": pire_nuit,
            "objectif": {"mots": mots, "tier": obj, "restants": restants,
                         "par_jour": par_jour, "jours": jours,
                         "fin": str(fin)},
            "rush": r}


def _dossier_auto_config(cfg, profil):
    """Applique au config.json les réglages calculés — SANS JAMAIS
    écraser un choix explicite du joueur (on ne remplit que le vide ou
    ce qui porte l'étiquette auto)."""
    try:
        d = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return
    r = d.get("rush") or {}
    chg = False
    if not r.get("couvre_feu") or r.get("couvre_feu_auto"):
        if r.get("couvre_feu") != profil["cf_conseil"]:
            r["couvre_feu"] = profil["cf_conseil"]
            chg = True
        r["couvre_feu_auto"] = True
    if profil["bons"]:
        fen = " · ".join(f"{h}h ({wr} % sur {n})"
                         for h, wr, n in profil["bons"])
        for k in ("fenetres_semaine", "fenetres_weekend"):
            if (not r.get(k) or r.get(k) == RUSH_DEFAUT[k]
                    or r.get(f"{k}_auto")):
                if r.get(k) != fen:
                    r[k] = fen
                    chg = True
                r[f"{k}_auto"] = True
    obj = profil["objectif"]["tier"]
    if obj in TIERS and not (r.get("objectif") or "").strip():
        r["objectif"] = obj
        chg = True
    if chg:
        d["rush"] = r
        try:
            CONFIG_PATH.write_text(
                json.dumps(d, indent=2, ensure_ascii=False),
                encoding="utf-8")
            vif = CFG_LIVE.get("ref")
            if isinstance(vif, dict):
                vif["rush"] = r
            journal("Programme calculé depuis tes parties : couvre-feu "
                    f"{r.get('couvre_feu')} · créneaux "
                    f"{r.get('fenetres_semaine', '—')}.")
        except Exception:
            pass


def rendu_dossier(profil, cfg, ia_txt=""):
    agg, rank = profil["agg"], profil["rank"]
    e = html.escape
    nom = f"{cfg.get('riot_id', '?')}#{cfg.get('tag_line', '?')}"
    tier = (rank or {}).get("tier", "")
    rang_txt = (f"{TIERS_FR.get(tier, tier)} "
                f"{DIVS_FR.get((rank or {}).get('rank', ''), '')} · "
                f"{(rank or {}).get('leaguePoints', 0)} LP"
                if rank else "Rang à découvrir")
    o = profil["objectif"]
    obj_l = TIERS_FR.get(o["tier"], o["tier"]) or "le palier au-dessus"
    allure = ""
    if o["restants"] and o["par_jour"] is not None:
        allure = (f"{o['restants']} LP d'ici au {o['fin']} — "
                  f"{o['par_jour']} LP/jour, c'est le rythme à tenir.")
    mots_j = (f"<p class='mots'>« {e(o['mots'])} »</p>"
              if o["mots"] else "")
    chips_t = "".join(f"<span class='chip t'>{e(c)}</span>"
                      for c in sorted(profil["pool"].get("tit") or [])[:4])
    chips_s = "".join(f"<span class='chip s'>{e(c)}</span>"
                      for c in sorted(profil["pool"].get("situ") or [])[:4])
    lacs = "".join(f"<div class='pt l'><b>{e(t)}</b><span>{x}</span></div>"
                   for t, x in profil["lacunes"]) or \
        "<div class='pt'><span>Encore trop peu de parties en base — " \
        "les lacunes chiffrées arrivent après quelques sessions.</span></div>"
    fors = "".join(f"<div class='pt f'><b>{e(t)}</b><span>{x}</span></div>"
                   for t, x in profil["forces"]) or \
        "<div class='pt'><span>Joue — tes appuis vont apparaître ici." \
        "</span></div>"
    heures_h = "".join(
        f"<div class='hr'><span class='mono'>{h:02d}h</span>"
        f"<div class='hb'><i style='width:{wr}%;background:"
        f"{'#3ddfa8' if wr >= 52 else '#ff5d73'}'></i></div>"
        f"<span class='hn'>{wr} % · {n} p.</span></div>"
        for h, wr, n in (agg.get("heures") or [])[:14] if n >= 3)
    nuit = ""
    if profil["pire_nuit"]:
        h0, wrt, n = profil["pire_nuit"]
        nuit = (f"Après {h0}h, ton winrate tombe à {wrt} % "
                f"(sur {n} parties). ")
    bloc_ia = (f"<div class='bloc'><h2>La lecture du coach</h2>"
               f"<p class='lect'>{ia_txt}</p></div>" if ia_txt else "")
    r = profil["rush"]
    return f"""<!doctype html>
<!-- autopsie v{__version__} -->
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Le dossier — {e(nom)}</title>
<style>
:root {{ --abyss:#131322; --panel:#1a1a2e; --line:#2b2b4a;
  --bone:#f0eef8; --fog:#8d8aa8; --gold:#8b7bff; --teal:#3ddfa8;
  --blood:#ff5d73; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--abyss); color:var(--bone);
  font:14px/1.55 system-ui,sans-serif; padding:30px 18px 70px; }}
main {{ max-width:760px; margin:0 auto; }}
.mono {{ font-family:"JetBrains Mono",Consolas,monospace; }}
h1 {{ font:700 30px "Space Grotesk",system-ui,sans-serif; margin:0; }}
h1 b {{ color:var(--gold); }}
.sous {{ color:var(--fog); margin:4px 0 20px; }}
.tuiles {{ display:grid; grid-template-columns:repeat(4,1fr); gap:10px;
  margin-bottom:14px; }}
.tu {{ background:var(--panel); border:1px solid var(--line);
  border-radius:12px; padding:14px 10px; text-align:center; }}
.tu b {{ display:block; font:700 19px "Space Grotesk",system-ui;
  color:var(--bone); }}
.tu span {{ color:var(--fog); font-size:10.5px; text-transform:uppercase;
  letter-spacing:.14em; }}
.bloc {{ background:var(--panel); border:1px solid var(--line);
  border-radius:12px; padding:16px 18px; margin-bottom:12px; }}
h2 {{ font:700 11px system-ui; text-transform:uppercase;
  letter-spacing:.18em; color:var(--fog); margin:0 0 10px; }}
.mots {{ font:600 16px "Space Grotesk",system-ui; color:var(--gold);
  margin:0 0 6px; }}
.deux {{ display:grid; grid-template-columns:1fr 1fr; gap:12px; }}
.pt {{ margin:0 0 10px; }}
.pt b {{ display:block; font-size:13px; }}
.pt.l b {{ color:var(--blood); }} .pt.f b {{ color:var(--teal); }}
.pt span {{ color:var(--fog); font-size:12.5px; }}
.chip {{ display:inline-block; border-radius:999px; padding:5px 12px;
  margin:0 6px 6px 0; font:600 12.5px system-ui; }}
.chip.t {{ background:#241c45; color:#c9bfff; border:1px solid #4b3f8f; }}
.chip.s {{ background:#10212e; color:#9ad7ff; border:1px solid #27516e; }}
.hr {{ display:grid; grid-template-columns:34px 1fr 86px; gap:9px;
  align-items:center; margin:4px 0; }}
.hb {{ height:9px; background:#101024; border-radius:99px;
  overflow:hidden; }}
.hb i {{ display:block; height:100%; }}
.hn {{ color:var(--fog); font-size:11px; text-align:right; }}
.lect {{ white-space:pre-wrap; margin:0; line-height:1.7; }}
.prog td {{ padding:4px 10px 4px 0; color:var(--fog); }}
.prog td+td {{ color:var(--bone); }}
#go {{ width:100%; background:var(--gold); color:#131322; border:0;
  border-radius:11px; padding:15px; font:700 15px system-ui;
  cursor:pointer; margin-top:8px; }}
#go:hover {{ filter:brightness(1.1); }}
</style></head><body><main>
<h1>Le dossier d'arrivée<b>.</b></h1>
<p class="sous">{e(nom)} — {(
    f"{profil['saison']['n']} parties classées cette saison "
    f"({profil['saison']['v']}V·{profil['saison']['d']}D), dont les "
    f"{profil['rows']} dernières passées au microscope."
    if profil.get('saison') else
    f"les {profil['rows']} dernières parties passées au microscope.")}
C'est TON programme, pas celui d'un autre.</p>
<div class="tuiles">
<div class="tu"><b>{rang_txt.split('·')[0].strip()}</b><span>rang</span></div>
<div class="tu"><b>{(profil.get('saison') or {}).get('wr',
    agg.get('wr', 0))} %</b><span>{(
    f"winrate saison · {profil['saison']['n']} p."
    if profil.get('saison') else
    f"winrate · {agg.get('n', 0)} p. analysées")}</span></div>
<div class="tu"><b>{e(str(agg.get('role', '?')))}</b><span>rôle détecté</span></div>
<div class="tu"><b>{obj_l}</b><span>objectif</span></div>
</div>
{bloc_ia}
<div class="bloc"><h2>Ton objectif</h2>
{mots_j}
<p style="margin:0;color:var(--fog)">Cap : <b style="color:var(--bone)">
{obj_l}{' IV' if o['tier'] in TIERS[:7] else ''}</b>. {e(allure)}</p>
</div>
<div class="deux">
<div class="bloc"><h2>Les chantiers</h2>{lacs}</div>
<div class="bloc"><h2>Tes appuis</h2>{fors}</div>
</div>
<div class="bloc"><h2>Ton pool</h2>
<p style="margin:0 0 8px;color:var(--fog);font-size:12px">Titulaires</p>
{chips_t or "<span class='hn'>à découvrir après tes premières parties</span>"}
<p style="margin:8px 0;color:var(--fog);font-size:12px">Situationnels</p>
{chips_s or "<span class='hn'>—</span>"}
</div>
<div class="bloc"><h2>Tes heures</h2>
{heures_h or "<p class='hn'>Pas encore assez de parties horodatées.</p>"}
<p style="margin:10px 0 0;color:var(--fog);font-size:12.5px">{nuit}
Couvre-feu conseillé par tes données : <b class="mono"
style="color:var(--bone)">{profil['cf_conseil']}</b> · configuré :
<b class="mono" style="color:var(--bone)">{e(str(r.get('couvre_feu') or '—'))}</b></p>
</div>
<div class="bloc"><h2>Le programme</h2>
<table class="prog">
<tr><td>Budget</td><td>{r.get('budget_semaine', 6)} parties/j en semaine ·
{r.get('budget_weekend', 10)} le week-end</td></tr>
<tr><td>Créneaux</td><td>{e(str(r.get('fenetres_semaine', '—')))}</td></tr>
<tr><td>Stop-loss</td><td>2 défaites de suite = fin du bloc, sans
exception</td></tr>
<tr><td>Le clavier</td><td>muet général minute 0 — il ne gagne pas
de LP</td></tr>
</table>
<button id="go" onclick="this.disabled=true;this.textContent=
'Ouverture…';fetch('/entrer').catch(function(){{}})">
Entrer dans l'appli →</button>
</div>
</main></body></html>"""


def construire_dossier(conn, cfg):
    """Construit BASE/dossier.html : le profil chiffré, les réglages
    auto, et la lecture du coach (IA si clé, sinon version maison)."""
    profil = construire_profil(conn, cfg)
    _dossier_auto_config(cfg, profil)
    profil["rush"] = {**RUSH_DEFAUT, **(CFG_LIVE.get("ref") or cfg).get(
        "rush", {})} if isinstance(CFG_LIVE.get("ref"), dict) else \
        profil["rush"]
    ia_txt = ""
    if (cfg.get("claude_api_key") or "").strip() and profil["rows"] >= 10:
        agg = profil["agg"]
        rap = [f"Joueur : {cfg.get('riot_id')}#{cfg.get('tag_line')}",
               f"Rang : {(profil['rank'] or {}).get('tier', '?')} "
               f"{(profil['rank'] or {}).get('rank', '')} "
               f"{(profil['rank'] or {}).get('leaguePoints', 0)} LP",
               f"Saison classée : "
               f"{(profil.get('saison') or {}).get('v', '?')}V/"
               f"{(profil.get('saison') or {}).get('d', '?')}D "
               f"({(profil.get('saison') or {}).get('wr', '?')} %) — "
               f"c'est le total officiel ; la base analysée en détail "
               f"couvre les {agg.get('n')} dernières parties "
               f"({agg.get('wr')} %, 20 dernières : "
               f"{agg.get('r20_wr')} %)",
               f"Rôle : {agg.get('role')}",
               "Pool : " + ", ".join(sorted(profil["pool"].get("tit")
                                            or [])),
               f"Objectif du joueur, ses mots : "
               f"{profil['objectif']['mots'] or '(non précisé)'}",
               f"Cap calculé : {profil['objectif']['tier']} — "
               f"{profil['objectif']['restants']} LP restants, "
               f"{profil['objectif']['par_jour']} LP/jour d'ici "
               f"{profil['objectif']['fin']}",
               f"Couvre-feu conseillé : {profil['cf_conseil']}",
               "Meilleures heures : " + " · ".join(
                   f"{h}h {wr}% ({n}p)" for h, wr, n in profil["bons"]),
               "Lacunes : " + " | ".join(
                   f"{t} — {x}" for t, x in profil["lacunes"]),
               "Forces : " + " | ".join(
                   f"{t} — {x}" for t, x in profil["forces"])]
        try:
            ia_txt = bilan_ia(cfg, "\n".join(rap),
                              systeme=PROMPT_DOSSIER) or ""
        except Exception as e_:
            print(f"   (lecture IA du dossier indisponible : {e_})")
    if not ia_txt:
        agg = profil["agg"]
        morceaux = []
        if profil["rank"]:
            s_ = profil.get("saison") or {}
            morceaux.append(
                f"Tu arrives en {TIERS_FR.get((profil['rank'] or {}).get('tier', ''), '?')} "
                f"avec {s_.get('wr', agg.get('wr'))} % de victoires sur "
                f"{s_.get('n', agg.get('n'))} parties classées — le "
                f"juge, maintenant, ce sont tes chiffres.")
        if profil["lacunes"]:
            morceaux.append(f"Chantier n°1 : "
                            f"{profil['lacunes'][0][0].lower()}.")
        if profil["bons"]:
            h, wr, n = profil["bons"][0]
            morceaux.append(f"Ton heure en or : {h}h "
                            f"({wr} % sur {n} parties).")
        if profil["objectif"]["par_jour"]:
            morceaux.append(
                f"Cap : {TIERS_FR.get(profil['objectif']['tier'], '')} — "
                f"{profil['objectif']['par_jour']} LP/jour suffisent. "
                f"Régulier bat brillant.")
        ia_txt = " ".join(morceaux)
    html_ = rendu_dossier(profil, cfg, ia_txt=html.escape(ia_txt))
    (BASE / "dossier.html").write_text(html_, encoding="utf-8")
    return profil


def page_reglages():
    """Le formulaire Réglages, prérempli depuis config.json (les clés
    ne sont jamais réaffichées : vide = inchangée)."""
    try:
        d = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    r = {**RUSH_DEFAUT, **(d.get("rush") or {})}
    e = html.escape
    pool_t = ", ".join(d.get("pool") or [])
    situ_t = ", ".join(d.get("pool_situationnels") or [])
    err = (ERR_SYNC.get("txt") or "").strip()
    banniere = (f"<div class='err'><b>Riot bloque la synchro :</b> "
                f"{e(err)}</div>" if err else "")
    return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Réglages — Autopsie</title>
<style>
:root {{ --abyss:#131322; --panel:#1a1a2e; --line:#2b2b4a;
  --bone:#f0eef8; --fog:#8d8aa8; --gold:#8b7bff; --teal:#3ddfa8; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--abyss); color:var(--bone);
  font:14px/1.5 system-ui,sans-serif; padding:26px 18px 60px; }}
main {{ max-width:620px; margin:0 auto; }}
h1 {{ font:700 26px "Space Grotesk",system-ui,sans-serif; margin:0 0 4px; }}
h1 b {{ color:var(--gold); }}
.sous {{ color:var(--fog); margin:0 0 18px; font-size:12.5px; }}
.bloc {{ background:var(--panel); border:1px solid var(--line);
  border-radius:12px; padding:16px 18px; margin-bottom:14px; }}
h2 {{ font:700 11px system-ui,sans-serif; text-transform:uppercase;
  letter-spacing:.18em; color:var(--fog); margin:0 0 12px; }}
label {{ display:block; color:var(--fog); font-size:12px; margin:10px 0 4px; }}
input[type=text], input[type=password], input[type=time],
input[type=number] {{ width:100%; background:#101024; color:var(--bone);
  border:1px solid var(--line); border-radius:8px; padding:9px 11px;
  font:13px "JetBrains Mono",Consolas,monospace; }}
input:focus {{ outline:none; border-color:var(--gold); }}
.deux {{ display:grid; grid-template-columns:1fr 1fr; gap:12px; }}
.case {{ display:flex; align-items:center; gap:10px; margin:8px 0; }}
.case input {{ width:18px; height:18px; accent-color:#8b7bff; }}
.n {{ color:var(--fog); font-size:11.5px; }}
.err {{ background:#2d1020; border:1px solid #ff5d73; color:#ffc2cd;
  border-radius:10px; padding:11px 13px; margin:0 0 14px;
  font-size:12.5px; line-height:1.6; }}
.err b {{ color:#ff5d73; }}
button {{ width:100%; background:var(--gold); color:#131322; border:0;
  border-radius:9px; padding:13px; font:700 14px system-ui,sans-serif;
  cursor:pointer; margin-top:6px; }}
a {{ color:var(--teal); }}
</style></head><body><main>
<h1>Réglages<b>.</b></h1>
<p class="sous">Enregistrés dans config.json et appliqués à chaud —
rien à relancer.</p>
{banniere}
<form method="post" action="/reglages">
<div class="bloc"><h2>Le joueur</h2>
<div class="deux">
<div><label>Pseudo Riot (sans le #)</label>
<input type="text" name="riot_id" placeholder="Nom d'invocateur"
  value="{e(str(d.get('riot_id') or ''))}"></div>
<div><label>Tag (après le #)</label>
<input type="text" name="tag_line" placeholder="EUW"
  value="{e(str(d.get('tag_line') or ''))}"></div>
</div>
<label>Ton objectif réel, dans tes mots</label>
<input type="text" name="objectif_reel"
  placeholder="Ex. : atteindre Diamant avant la fin de la saison"
  value="{e(str(d.get('objectif_reel') or ''))}">
<p class="n">Tu peux coller « Nom#TAG » entier dans le premier champ :
je sépare tout seul. Changer de joueur relance la synchronisation sur
son compte ; changer d'objectif recalcule le programme.</p>
</div>
<div class="bloc"><h2>Le rush</h2>
<div class="deux">
<div><label>Couvre-feu</label>
<input type="time" name="couvre_feu" value="{e(str(r.get('couvre_feu', '20:30')))}"></div>
<div><label>Rappel du bloc (semaine)</label>
<input type="time" name="rappel_heure" value="{e(str(d.get('rappel_heure', '16:25')))}"></div>
<div><label>Budget parties / jour (semaine)</label>
<input type="number" name="budget_semaine" min="1" max="20"
  value="{int(r.get('budget_semaine', 6))}"></div>
<div><label>Budget week-end</label>
<input type="number" name="budget_weekend" min="1" max="30"
  value="{int(r.get('budget_weekend', 10))}"></div>
</div></div>
<div class="bloc"><h2>Le pool</h2>
<label>Titulaires imposés (vide = détection automatique)</label>
<input type="text" name="pool" placeholder="Jinx, Karthus"
  value="{e(pool_t)}">
<label>Situationnels</label>
<input type="text" name="pool_situationnels" placeholder="Tristana, Vayne"
  value="{e(situ_t)}">
</div>
<div class="bloc"><h2>Le Studio (bêta)</h2>
<div class="case"><input type="checkbox" id="st" name="studio" value="1"
  {"checked" if d.get("studio") else ""}>
<label for="st" style="margin:0;color:var(--bone)">Clips vidéo des
bascules via le client replay</label></div>
<label>Clips maximum par autopsie</label>
<input type="number" name="studio_clips_max" min="1" max="20"
  value="{int(d.get('studio_clips_max', 8) or 8)}">
</div>
<div class="bloc"><h2>Les clés</h2>
<label>Clé Riot (vide = inchangée)</label>
<input type="password" name="api_key" placeholder="RGAPI-… (inchangée si vide)">
<label>Clé Claude — revues et bilans rédigés (vide = inchangée)</label>
<input type="password" name="claude_api_key"
  placeholder="sk-ant-… (inchangée si vide)">
<p class="n">Les clés ne sont jamais réaffichées ici. Pour retirer la
clé Claude : tape exactement <b>aucune</b>.</p>
</div>
<button type="submit">Enregistrer</button>
</form>
</main></body></html>"""


def serveur_ui(port_voulu=27315):
    """Démarre en arrière-plan le serveur de la fenêtre unique.
    Rend le port réellement utilisé."""
    import http.server
    import socketserver
    import threading

    class _H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _rep(self, code, ctype, corps):
            self.send_response(code)
            self.send_header("Content-Type", f"{ctype}; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(corps)))
            self.end_headers()
            try:
                self.wfile.write(corps)
            except Exception:
                pass

        def do_POST(self):
            if self.path.split("?")[0] == "/reglages":
                try:
                    taille = int(self.headers.get("Content-Length", 0))
                    brut = self.rfile.read(taille).decode("utf-8")
                    _poster_reglages(brut)
                    self._rep(200, "text/html", (
                        "<!doctype html><body style='background:#131322;"
                        "color:#3ddfa8;font:16px system-ui;display:flex;"
                        "align-items:center;justify-content:center;"
                        "height:96vh'>Enregistré ✓"
                        "<script>setTimeout(function(){window.location="
                        "'/page/dashboard';},900);</script></body>"
                    ).encode("utf-8"))
                except Exception as e:
                    self._rep(200, "text/html",
                              (f"<body style='background:#131322;"
                               f"color:#ff5d73;font:14px system-ui;"
                               f"padding:40px'>Réglages non enregistrés"
                               f" : {html.escape(str(e))}</body>"
                               ).encode("utf-8"))
            elif self.path.split("?")[0] == "/objectif":
                try:
                    taille = int(self.headers.get("Content-Length", 0))
                    brut = self.rfile.read(taille).decode("utf-8")
                    ok_ = _poster_objectif(brut)
                    self._rep(200, "text/html", (
                        "<!doctype html><body style='background:#131322;"
                        "color:#3ddfa8;font:16px system-ui;display:flex;"
                        "align-items:center;justify-content:center;"
                        "height:96vh'>"
                        + ("C'est noté — je construis ton programme…"
                           if ok_ else "Dis-moi au moins un mot !")
                        + "</body>").encode("utf-8"))
                except Exception as e_:
                    self._rep(200, "text/plain",
                              f"pépin : {e_}".encode("utf-8"))
            elif self.path.split("?")[0] == "/coach":
                try:
                    taille = int(self.headers.get("Content-Length", 0))
                    brut = self.rfile.read(taille).decode("utf-8")
                    q = (urllib.parse.parse_qs(brut).get("q")
                         or [""])[0].strip()[:1500]
                    if not q:
                        ok, txt = False, "Dis-moi quelque chose !"
                    elif COACH_FIL["occupe"]:
                        ok, txt = False, ("Je finis de répondre au "
                                          "message précédent — renvoie "
                                          "le tien dans un instant.")
                    else:
                        COACH_FIL["occupe"] = True
                        try:
                            cfg_c = CFG_LIVE.get("ref")
                            if not isinstance(cfg_c, dict):
                                cfg_c = json.loads(
                                    CONFIG_PATH.read_text(
                                        encoding="utf-8"))
                            ok, txt = coach_repondre(q, cfg_c)
                        finally:
                            COACH_FIL["occupe"] = False
                    self._rep(200, "application/json",
                              json.dumps({"ok": ok, "txt": txt},
                                         ensure_ascii=False)
                              .encode("utf-8"))
                except Exception as e_:
                    self._rep(200, "application/json", json.dumps(
                        {"ok": False,
                         "txt": f"Pépin côté moteur : {e_}"},
                        ensure_ascii=False).encode("utf-8"))
            else:
                self._rep(404, "text/plain", b"?")

        def do_GET(self):
            chemin = self.path.split("?")[0]
            if chemin == "/":
                self._rep(200, "text/html", SHELL_UI.encode("utf-8"))
            elif chemin == "/fin-session":
                DEMANDES_UI["fin_session"] = True
                self._rep(200, "application/json", b'{"ok": true}')
            elif chemin == "/entrer":
                definir_vue("dashboard")
                self._rep(200, "application/json", b'{"ok": true}')
            elif chemin == "/autopsier":
                qs = urllib.parse.parse_qs(
                    urllib.parse.urlparse(self.path).query)
                mid_q = (qs.get("m") or [""])[0]
                if mid_q and len(mid_q) <= 24 and all(
                        c.isalnum() or c == "_" for c in mid_q):
                    DEMANDES_UI["autopsie"] = mid_q
                    self._rep(200, "application/json", b'{"ok": true}')
                else:
                    self._rep(404, "text/plain", b"?")
            elif chemin == "/comptes":
                lst = []
                for f in sorted(BASE.glob("autopsie*.db"),
                                key=lambda p: (p.name != "autopsie.db",
                                               p.name)):
                    try:
                        c2 = sqlite3.connect(f)
                        r2 = c2.execute("SELECT value FROM meta WHERE "
                                        "key='riot_id'").fetchone()
                        c2.close()
                        nom = json.loads(r2[0]) if r2 else f.name
                    except Exception:
                        nom = f.name
                    lst.append({"db": f.name, "nom": nom,
                                "actif": f == DB_PATH})
                self._rep(200, "application/json",
                          json.dumps(lst, ensure_ascii=False)
                          .encode("utf-8"))
            elif chemin == "/page/compte":
                qs = urllib.parse.parse_qs(
                    urllib.parse.urlparse(self.path).query)
                nom_db = (qs.get("db") or [""])[0]
                sain = (nom_db.startswith("autopsie")
                        and nom_db.endswith(".db")
                        and "/" not in nom_db and "\\" not in nom_db
                        and ".." not in nom_db
                        and (BASE / nom_db).exists())
                if not sain:
                    self._rep(404, "text/plain", b"?")
                else:
                    try:
                        c2 = sqlite3.connect(BASE / nom_db)
                        page = construire_dashboard(c2)
                        c2.close()
                        self._rep(200, "text/html",
                                  page.encode("utf-8"))
                    except Exception as e:
                        self._rep(200, "text/html",
                                  ("<body style='background:#131322;"
                                   "color:#8d8aa8;font:14px system-ui;"
                                   "padding:40px'>Cette base est encore "
                                   f"vide ou illisible ({e}). Lance une "
                                   "partie sur ce compte avec l'appli "
                                   "ouverte, et la vue se remplira."
                                   "</body>").encode("utf-8"))
            elif chemin == "/etat":
                DERNIER_POLL["t"] = time.time()
                nom = VUE_UI["nom"]
                fich = PAGES_UI.get(nom)
                if fich:
                    f = BASE / fich
                    rev = int(f.stat().st_mtime) if f.exists() else 0
                else:
                    rev = len(JOURNAL_UI)
                self._rep(200, "application/json",
                          json.dumps({"vue": nom, "rev": rev,
                                      "notifs": NOTIFS_UI[-8:]}).encode())
            elif chemin == "/journal":
                self._rep(200, "application/json",
                          json.dumps(JOURNAL_UI[-60:],
                                     ensure_ascii=False).encode("utf-8"))
            elif chemin == "/page/demarrage":
                self._rep(200, "text/html",
                          PAGE_DEMARRAGE.encode("utf-8"))
            elif chemin == "/page/reglages":
                self._rep(200, "text/html",
                          page_reglages().encode("utf-8"))
            elif chemin == "/page/coach":
                self._rep(200, "text/html",
                          page_coach().encode("utf-8"))
            elif chemin == "/page/objectif":
                self._rep(200, "text/html",
                          page_objectif().encode("utf-8"))
            elif chemin == "/page/dossier":
                fich = BASE / "dossier.html"
                neuf = "neuf=1" in self.path
                vieux = (not fich.exists()
                         or time.time() - fich.stat().st_mtime > 6 * 3600
                         or f"autopsie v{__version__}" not in
                         fich.read_text(encoding="utf-8",
                                        errors="ignore")[:200])
                if neuf or vieux:
                    try:
                        cfg_d = CFG_LIVE.get("ref")
                        if not isinstance(cfg_d, dict):
                            cfg_d = json.loads(CONFIG_PATH.read_text(
                                encoding="utf-8"))
                        c_ = db_connect()
                        construire_dossier(c_, cfg_d)
                        c_.close()
                    except Exception as e_:
                        journal(f"Dossier impossible pour l'instant : "
                                f"{e_}")
                if fich.exists():
                    self._rep(200, "text/html", fich.read_bytes())
                else:
                    self._rep(404, "text/plain",
                              "pas encore de dossier — lance une "
                              "synchronisation d'abord".encode("utf-8"))
            elif chemin.startswith("/clips/"):
                mx = chemin.split("/")
                sain = (len(mx) == 4 and ".." not in chemin
                        and mx[2].replace("_", "").isalnum()
                        and mx[3].startswith("bascule-")
                        and mx[3].endswith(".webm")
                        and mx[3][8:-5].isdigit())
                fch = (BASE / "clips" / mx[2] / mx[3]) if sain else None
                if fch is not None and fch.exists():
                    self._rep(200, "video/webm", fch.read_bytes())
                else:
                    self._rep(404, "text/plain", b"?")
            elif chemin.startswith("/page/"):
                nom = chemin[6:]
                if (nom in PAGES_UI and PAGES_UI[nom]
                        and (BASE / PAGES_UI[nom]).exists()):
                    self._rep(200, "text/html",
                              (BASE / PAGES_UI[nom]).read_bytes())
                else:
                    self._rep(200, "text/html",
                              b"<body style='background:#131322;"
                              b"color:#8d8aa8;font:14px system-ui;"
                              b"padding:40px'>Rien ici pour l'instant.")
            else:
                self._rep(404, "text/plain", b"?")

    def _poster_reglages(brut):
        """Fusionne le formulaire Réglages dans config.json (disque)
        ET dans le cfg vivant du moteur. Les clés vides restent
        inchangées."""
        q = urllib.parse.parse_qs(brut, keep_blank_values=True)

        def un(k):
            return (q.get(k) or [""])[0].strip()

        try:
            d = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        rid = un("riot_id")
        tag = un("tag_line").lstrip("#").strip()
        if "#" in rid:
            rid, reste = rid.split("#", 1)
            rid = rid.strip()
            if reste.strip():
                tag = reste.strip().lstrip("#").strip()
        chg_joueur = False
        if rid and rid != (d.get("riot_id") or ""):
            d["riot_id"] = rid
            chg_joueur = True
        if tag and tag != (d.get("tag_line") or ""):
            d["tag_line"] = tag
            chg_joueur = True
        if chg_joueur:
            try:    # l'identité change : on oublie l'ancre puuid locale
                c_ = db_connect()
                c_.execute("DELETE FROM meta WHERE key IN "
                           "('puuid','riot_id')")
                c_.commit()
                c_.close()
            except Exception:
                pass
            journal(f"Nouveau joueur suivi : {d.get('riot_id')}#"
                    f"{d.get('tag_line')} — je re-synchronise sur "
                    f"son compte.")
        objr = un("objectif_reel")
        if objr and objr != (d.get("objectif_reel") or ""):
            d["objectif_reel"] = objr
            bas_ = objr.lower()
            for cle_, t_ in PALIERS_SAISIE.items():
                if cle_ in bas_:
                    r0 = d.get("rush") or {}
                    r0["objectif"] = t_
                    d["rush"] = r0
                    break
        r = {**RUSH_DEFAUT, **(d.get("rush") or {})}
        if un("couvre_feu"):
            r["couvre_feu"] = un("couvre_feu")
        d["rush"] = r
        if un("rappel_heure"):
            d["rappel_heure"] = un("rappel_heure")
        for k, lo, hi in (("budget_semaine", 1, 20),
                          ("budget_weekend", 1, 30)):
            try:
                r[k] = min(hi, max(lo, int(un(k))))
            except Exception:
                pass
        for k in ("pool", "pool_situationnels"):
            vals = [x.strip() for x in un(k).split(",") if x.strip()]
            if vals:
                d[k] = vals
            else:
                d.pop(k, None)
        d["studio"] = "studio" in q
        try:
            d["studio_clips_max"] = min(20, max(1, int(
                un("studio_clips_max"))))
        except Exception:
            pass
        if un("api_key"):
            d["api_key"] = un("api_key").strip('"').strip("'")
        cl = un("claude_api_key")
        if cl.lower() == "aucune":
            d.pop("claude_api_key", None)
        elif cl:
            d["claude_api_key"] = cl
        CONFIG_PATH.write_text(
            json.dumps(d, indent=2, ensure_ascii=False),
            encoding="utf-8")
        vif = CFG_LIVE.get("ref")
        if isinstance(vif, dict):
            for k in ("studio", "studio_clips_max", "api_key",
                      "claude_api_key", "rappel_heure", "pool",
                      "pool_situationnels", "rush", "riot_id",
                      "tag_line", "objectif_reel"):
                if k in d:
                    vif[k] = d[k]
                elif k in ("claude_api_key", "pool",
                           "pool_situationnels"):
                    vif.pop(k, None)
        journal("Réglages enregistrés — appliqués à chaud.")

    class _Srv(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    if SRV_UI["port"]:
        return SRV_UI["port"]
    srv = None
    for port in (port_voulu, 0):
        try:
            srv = _Srv(("127.0.0.1", port), _H)
            break
        except OSError:
            continue
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    SRV_UI["port"] = srv.server_address[1]
    return SRV_UI["port"]


# ----------------------------------------------------------------------------
# Client LoL (LCU API locale) : lecture seule de la champ select
# ----------------------------------------------------------------------------
def trouver_lockfile(cfg):
    cands = [cfg.get("lcu_lockfile"),
             r"C:\Riot Games\League of Legends\lockfile",
             r"D:\Riot Games\League of Legends\lockfile"]
    for c in cands:
        if c and Path(c).exists():
            return Path(c)
    return None


def lcu_champ_select(cfg):
    """Retourne (session, raison). session=None si pas en champ select."""
    lf = trouver_lockfile(cfg)
    if not lf:
        return None, "client fermé"
    try:
        parts = lf.read_text(encoding="utf-8", errors="ignore").split(":")
        port, pwd = parts[2], parts[3]
    except Exception:
        return None, "lockfile illisible"
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    auth = base64.b64encode(f"riot:{pwd}".encode()).decode()
    req = urllib.request.Request(
        f"https://127.0.0.1:{port}/lol-champ-select/v1/session",
        headers={"Authorization": f"Basic {auth}"})
    try:
        with urllib.request.urlopen(req, timeout=3, context=ctx) as r:
            return json.loads(r.read().decode("utf-8")), "ok"
    except urllib.error.HTTPError as e:
        return None, "hors champ select" if e.code == 404 else f"LCU {e.code}"
    except Exception:
        return None, "client injoignable"


def lcu_compte(cfg):
    """Le compte actuellement connecté dans le client LoL :
    ('Nom', 'TAG') ou None si client fermé / pas connecté."""
    lf = trouver_lockfile(cfg)
    if not lf:
        return None
    try:
        parts = lf.read_text(encoding="utf-8", errors="ignore").split(":")
        port, pwd = parts[2], parts[3]
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        auth = base64.b64encode(f"riot:{pwd}".encode()).decode()
        req = urllib.request.Request(
            f"https://127.0.0.1:{port}/lol-summoner/v1/current-summoner",
            headers={"Authorization": f"Basic {auth}"})
        with urllib.request.urlopen(req, timeout=3, context=ctx) as r:
            d = json.loads(r.read().decode("utf-8"))
        g = d.get("gameName") or (d.get("displayName") or "").split("#")[0]
        t = d.get("tagLine", "")
        return (g, t) if g and t else None
    except Exception:
        return None


def activer_compte(cfg, g, t):
    """Pointe l'appli sur le compte g#t : cfg (en mémoire) + base DÉDIÉE.
    Un compte = une base ; le principal garde autopsie.db, chaque autre
    compte a la sienne (autopsie-<nom>.db). Rend True si on a basculé."""
    global DB_PATH
    if (g.lower(), t.lower()) == (cfg.get("riot_id", "").lower(),
                                  cfg.get("tag_line", "").lower()):
        return False
    try:
        principal = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        principal = {}
    if (g.lower(), t.lower()) == ((principal.get("riot_id") or "").lower(),
                                  (principal.get("tag_line") or "").lower()):
        DB_PATH = BASE / "autopsie.db"
    else:
        brut = f"{g}-{t}".lower()
        slug = "".join(c if c.isalnum() else "-" for c in brut)
        while "--" in slug:
            slug = slug.replace("--", "-")
        DB_PATH = BASE / f"autopsie-{slug.strip('-')}.db"
    cfg["riot_id"], cfg["tag_line"] = g, t
    return True


def reparer_identite(cfg):
    """Le puuid de la base principale est le juge de paix. Si
    l'étiquette (riot_id) de autopsie.db ou config.json ne correspond
    plus au vrai propriétaire — séquelle du bug 1.5.x, ou compte
    renommé — on réaligne tout, automatiquement, avant de démarrer."""
    chemin = BASE / "autopsie.db"
    if not chemin.exists() or not cfg.get("api_key"):
        return
    try:
        c = sqlite3.connect(chemin)
        c.execute("CREATE TABLE IF NOT EXISTS meta("
                  "key TEXT PRIMARY KEY, value TEXT)")

        def lit(k):
            r = c.execute("SELECT value FROM meta WHERE key=?",
                          (k,)).fetchone()
            return json.loads(r[0]) if r else None

        stamp, puuid = lit("riot_id"), lit("puuid")
        if not puuid:
            c.close()
            return
        acc = riot_get(f"https://{ROUTING}.api.riotgames.com/riot/"
                       f"account/v1/accounts/by-puuid/{puuid}",
                       cfg["api_key"]) or {}
        g, t = acc.get("gameName"), acc.get("tagLine")
        if not (g and t):
            c.close()
            return
        vrai = f"{g}#{t}"
        if (stamp or "").lower() != vrai.lower():
            c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)",
                      ("riot_id", json.dumps(vrai)))
            c.commit()
            journal(f"Réparation : autopsie.db appartient à {vrai} — "
                    f"étiquette corrigée.")
        c.close()
        cfg_id = f"{cfg.get('riot_id', '')}#{cfg.get('tag_line', '')}"
        if cfg_id.lower() != vrai.lower():
            cfg["riot_id"], cfg["tag_line"] = g, t
            try:
                disque = json.loads(
                    CONFIG_PATH.read_text(encoding="utf-8"))
            except Exception:
                disque = {}
            disque["riot_id"], disque["tag_line"] = g, t
            CONFIG_PATH.write_text(
                json.dumps(disque, indent=2, ensure_ascii=False),
                encoding="utf-8")
            print(f"   Réparation : config.json réaligné sur le compte "
                  f"principal {vrai}.")
    except Exception as e:
        print(f"   (vérification d'identité sautée : {e})")


def live_game():
    """Live Client Data API du client de jeu (officielle, locale, lecture
    seule) : disponible uniquement pendant une partie."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(
                "https://127.0.0.1:2999/liveclientdata/allgamedata",
                timeout=2, context=ctx) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


# ----------------------------------------------------------------------------
# Matchups personnels (depuis TA base, pas des moyennes mondiales)
# ----------------------------------------------------------------------------
def matchups(rows, pick=None, mini=2, role=None):
    """[(adversaire direct, n, wr%)] triés par winrate décroissant."""
    role = role or role_principal(rows)
    acc = {}
    for r in rows:
        if not r.get("opp_adc") or r["position"] not in ("", role):
            continue
        if pick and r["champion"] != pick:
            continue
        n, w = acc.get(r["opp_adc"], (0, 0))
        acc[r["opp_adc"]] = (n + 1, w + r["win"])
    out = [(o, n, round(100 * w / n)) for o, (n, w) in acc.items() if n >= mini]
    return sorted(out, key=lambda t: -t[2])


def nemesis(rows):
    """Ton pire adversaire récurrent — seulement s'il te bat vraiment."""
    pires = sorted((m for m in matchups(rows, mini=3) if m[2] <= 50),
                   key=lambda t: t[2])
    return pires[0] if pires else None


def compagnons(conn, rows, mini=4):
    """Coéquipiers récurrents (des premades, presque à coup sûr) :
    winrate AVEC eux contre winrate SANS eux. Le duo, mesuré."""
    if not rows:
        return []
    tot_n, tot_w = len(rows), sum(r["win"] for r in rows)
    out = []
    for pid, nom, n, w in conn.execute("""
            SELECT a.puuid, MAX(a.riot_id), COUNT(*), SUM(m.win)
            FROM allies a JOIN matches m ON m.match_id = a.match_id
            WHERE m.remake = 0 GROUP BY a.puuid
            HAVING COUNT(*) >= ?""", (mini,)):
        if n >= tot_n:                      # artefact / soi-même
            continue
        sans_n = tot_n - n
        out.append({"puuid": pid, "nom": nom, "n": n,
                    "wr_avec": round(100 * w / n),
                    "wr_sans": round(100 * (tot_w - w) / sans_n)
                    if sans_n else 0})
    return sorted(out, key=lambda c: -c["n"])[:6]


def police_live(conn, rows, pool, role):
    """La POLICE DU RUSH : détecte en direct, sur les parties du jour, les
    pratiques contre-productives, et rend [(clé, titre, texte)] à toaster.
    Chaque clé contient la date : l'alerte ne part qu'une fois par jour."""
    alertes = []
    auj = [r for r in rows if r["day"] == date.today()]
    if not auj:
        return alertes
    jour = str(date.today())

    # 1 — champion hors pool joué aujourd'hui
    off = [r for r in auj
           if classer(r["champion"], r["position"], pool, role) == "off"]
    vus = set()
    for r in off:
        c = r["champion"]
        if c in vus:
            continue
        vus.add(c)
        carriere = [x for x in rows if x["champion"] == c]
        n, wr = len(carriere), _wr(carriere)
        if n >= 5 and wr <= 46:
            alertes.append((f"pol_champ_{c}_{jour}",
                            f"STOP — {c} te coûte",
                            f"{wr}% sur {n} parties, et il est hors pool. "
                            f"Chaque partie dessus est un impôt sur le rush "
                            f"— retour aux titulaires."))
        elif n <= 4:
            alertes.append((f"pol_neuf_{c}_{jour}",
                            f"STOP — {c}, en plein rush ?",
                            f"Champion quasi neuf ({n} partie(s) en base). "
                            f"La taxe d'apprentissage se paie en LP : les "
                            f"découvertes vont en normal, pas en classée."))
    if len(off) >= 2:
        alertes.append((f"pol_off2_{jour}",
                        "STOP — deux parties hors pool aujourd'hui",
                        "Le pool du rush, c'est les titulaires et rien "
                        "d'autre. La prochaine se joue sur un main."))

    # 2 — les duos du jour
    ids = tuple(r["match_id"] for r in auj)
    q = (f"SELECT a.riot_id, a.puuid, m.win FROM allies a "
         f"JOIN matches m ON m.match_id = a.match_id "
         f"WHERE a.match_id IN ({','.join('?' * len(ids))})")
    par_allie = {}
    for nom, pid, win in conn.execute(q, ids):
        e = par_allie.setdefault(pid, {"nom": nom, "n": 0, "v": 0})
        e["n"] += 1
        e["v"] += win
    histo = {c["puuid"]: c for c in compagnons(conn, rows, mini=8)}
    for pid, e in par_allie.items():
        h = histo.get(pid)
        if h and h["wr_avec"] - h["wr_sans"] <= -8:
            alertes.append((f"pol_duoh_{e['nom']}_{jour}",
                            f"STOP duo — {e['nom']}",
                            f"Vos chiffres : {h['wr_avec']}% ensemble sur "
                            f"{h['n']} parties, {h['wr_sans']}% sans. Le "
                            f"rush se joue sans ce duo — gardez la flex."))
        d = e["n"] - e["v"]
        if e["n"] >= 3 and d >= 2 and e["v"] * 3 <= e["n"]:
            alertes.append((f"pol_duoj_{e['nom']}_{jour}",
                            "STOP — le duo du jour ne prend pas",
                            f"{e['v']}V-{d}D avec {e['nom']} aujourd'hui. "
                            f"On ne force pas un duo qui ne prend pas : "
                            f"bloc solo, ou on ferme."))
    return alertes


# ----------------------------------------------------------------------------
# LE VERDICT DU COACH — les patterns d'analyse, codés en détecteurs.
# Chaque détecteur rend (sévérité, classe, titre, texte) ou None.
# sévérité : plus c'est haut, plus ça passe en tête. classe : bon/mauvais/info.
# ----------------------------------------------------------------------------
def _wr(liste):
    return round(100 * sum(r["win"] for r in liste) / len(liste)) if liste else 0


def verdict_coach(rows, agg, pool, cib, rank, duos=None):
    v = []
    if len(rows) < 10:
        return [(0, "info", "Base trop jeune",
                 "Joue (ou lance --deep 300) : les verdicts arrivent "
                 "dès ~10 parties en base.")]
    recents60 = rows[-60:]

    # 0 — La journée d'hier : un verdict qui change chaque jour
    hier = date.fromordinal(date.today().toordinal() - 1)
    rh = [r for r in rows if r["day"] == hier]
    if rh:
        vh = sum(1 for r in rh if r["win"])
        dh = len(rh) - vh
        if vh > dh:
            v.append((88, "bon",
                      f"Hier : {vh}V·{dh}D — le momentum est réel",
                      f"{len(rh)} partie(s), bilan positif. La recette "
                      f"d'hier est la consigne d'aujourd'hui : mêmes "
                      f"champions, mêmes horaires, même stop."))
        elif dh > vh:
            v.append((88, "mauvais",
                      f"Hier : {vh}V·{dh}D — page tournée",
                      f"Le rouge d'hier ne se rembourse pas en force : "
                      f"il se dilue dans une session propre. Première "
                      f"game du jour = la plus soignée, pool strict."))
        else:
            v.append((82, "info", f"Hier : {vh}V·{dh}D — équilibre",
                      f"Ni rampe ni trou. C'est aujourd'hui qui fait la "
                      f"différence : vise 3 victoires dans la fenêtre."))

    # 1 — Le chantier KPI : la cible la plus ratée des 20 dernières
    ecarts = []
    if agg["r20_deaths"] is not None and agg["r20_deaths"] > cib["deaths"]:
        ecarts.append((agg["r20_deaths"] - cib["deaths"], "mauvais",
                       "Le chantier : les morts",
                       f"{fnum(agg['r20_deaths'])} morts/partie sur les 20 "
                       f"dernières (cible ≤ {fnum(cib['deaths'])}). Chaque mort "
                       f"doit acheter quelque chose — un objectif, pas une vague."))
    if cib["cs_min"] and agg["r20_cs"] is not None and agg["r20_cs"] < cib["cs_min"]:
        ecarts.append((cib["cs_min"] - agg["r20_cs"], "mauvais",
                       "Le chantier : le farm",
                       f"{fnum(agg['r20_cs'])} CS/min sur les 20 dernières "
                       f"(cible ≥ {fnum(cib['cs_min'])} à ton rang). "
                       f"~0,7 CS/min = un composant d'objet par partie."))
    if agg["r20_kp"] is not None and agg["r20_kp"] < cib["kp"]:
        ecarts.append(((cib["kp"] - agg["r20_kp"]) / 4, "mauvais",
                       "Le chantier : la présence",
                       f"{fnum(agg['r20_kp'])}% de participation aux kills "
                       f"(cible ≥ {fnum(cib['kp'])}%). Tu joues trop sur ton "
                       f"île : 30 s avant chaque objectif, sois du bon côté."))
    if ecarts:
        pire = max(ecarts, key=lambda e: e[0])
        v.append((90 + pire[0], pire[1], pire[2], pire[3]))

    # 2 — Forme : les 20 dernières vs la saison
    if agg["n"] >= 30 and abs(agg["r20_wr"] - agg["wr"]) >= 8:
        chaud = agg["r20_wr"] > agg["wr"]
        v.append((70, "bon" if chaud else "mauvais",
                  "En feu" if chaud else "En chute",
                  f"{agg['r20_wr']}% sur les 20 dernières contre {agg['wr']}% "
                  f"de saison — "
                  + ("la série est là : protège-la (sessions courtes)."
                     if chaud else
                     "coupe la spirale : session courte demain, sur ton main.")))

    # 3 — Fuite hors pool
    hors = [r for r in recents60
            if classer(r["champion"], r["position"], pool, agg["role"]) == "off"]
    if len(hors) >= 8 and _wr(hors) <= 46:
        noms = {}
        for r in hors:
            noms[r["champion"]] = noms.get(r["champion"], 0) + 1
        top = ", ".join(f"{c} ({n})" for c, n in
                        sorted(noms.items(), key=lambda kv: -kv[1])[:3])
        v.append((85, "mauvais", "La fuite hors pool",
                  f"{len(hors)} parties récentes hors de ton pool à "
                  f"{_wr(hors)}% ({top}). Les expériences vont en normal — "
                  f"tes mains paient le loyer."))

    # 4 — Taxe d'apprentissage (nouveau champion récent)
    maintenant = rows[-1]["ts"]
    premiers = {}
    for r in rows:
        premiers.setdefault(r["champion"], r["ts"])
    for c, t0 in premiers.items():
        parties = [r for r in rows if r["champion"] == c]
        if (maintenant - t0 < 45 * 86400_000 and len(parties) >= 12
                and len(rows) - len(parties) > 20):
            m = len(parties) // 2
            tot, fin = _wr(parties), _wr(parties[m:])
            if fin >= 55:
                v.append((60, "bon", f"Taxe payée : {c}",
                          f"{len(parties)} parties depuis son adoption — "
                          f"{tot}% au total mais {fin}% sur la 2e moitié : "
                          f"l'apprentissage est rentabilisé, continue."))
            elif tot <= 48:
                v.append((80, "mauvais", f"Taxe en cours : {c}",
                          f"{len(parties)} parties à {tot}% depuis son "
                          f"adoption ({fin}% récemment). Un nouveau champion "
                          f"en pleine saison, c'est ça la facture — finis "
                          f"l'apprentissage en normal."))
            break

    # 5 — Usure d'un titulaire
    for c in pool["tit"]:
        parties = [r for r in rows if r["champion"] == c]
        if len(parties) >= 25 and _wr(parties) >= 52 and _wr(parties[-12:]) <= 42:
            v.append((75, "mauvais", f"Usure : {c}",
                      f"{_wr(parties)}% en carrière mais "
                      f"{_wr(parties[-12:])}% sur les 12 dernières — ce n'est "
                      f"pas le champion, c'est le pilote automatique. "
                      f"Au banc quelques jours, un autre titulaire revient."))
            break

    # 6 — Le gagnant silencieux
    recents30 = rows[-30:]
    for c, n, wr, *_ in agg["champs"]:
        part = sum(1 for r in recents30 if r["champion"] == c)
        if n >= 10 and wr >= 56 and part <= max(2, len(recents30) * 0.12):
            v.append((55, "bon", f"Le gagnant silencieux : {c}",
                      f"{wr}% sur {n} parties… et presque plus joué "
                      f"({part} des 30 dernières). Il gagne à chaque fois "
                      f"qu'on le touche — réactive-le."))
            break

    # 7 — Le créneau en or / la zone rouge
    gros = [(h, wr, n) for h, wr, n in agg["heures"] if n >= 6]
    if len(gros) >= 2:
        best = max(gros, key=lambda t: t[1])
        pire = min(gros, key=lambda t: t[1])
        if best[1] - pire[1] >= 12:
            v.append((65, "info", "Tes LP ont une horloge",
                      f"{best[1]}% à {best[0]}h ({best[2]} p.) contre "
                      f"{pire[1]}% à {pire[0]}h ({pire[2]} p.). L'heure à "
                      f"laquelle tu lances pèse plus que ton pick : vise "
                      f"{best[0]}h, déserte {pire[0]}h."))

    # 8 — La némésis
    nem = nemesis(rows)
    if nem:
        v.append((50, "info", f"Ta némésis : {nem[0]}",
                  f"{nem[2]}% sur {nem[1]} parties contre ce champion. "
                  f"Ban par défaut, ou plan de lane spécifique."))

    # 8 bis — Le duo qui coûte / le duo qui porte
    for c in (duos or []):
        d = c["wr_avec"] - c["wr_sans"]
        if c["n"] >= 8 and d <= -8:
            v.append((77, "mauvais", f"Le duo qui coûte : {c['nom']}",
                      f"{c['wr_avec']}% sur {c['n']} parties ensemble, contre "
                      f"{c['wr_sans']}% sans. L'amitié est gratuite — ce duo, "
                      f"non. Gardez-le pour la flex."))
            break
        if c["n"] >= 5 and d >= 8:
            v.append((56, "bon", f"Le duo qui porte : {c['nom']}",
                      f"{c['wr_avec']}% sur {c['n']} parties ensemble, contre "
                      f"{c['wr_sans']}% sans. Maximise les blocs avec lui."))
            break

    # 9 — Volume de session
    exces = [(d, n) for d, n in agg["jours"] if n > SESSION_MAX + 1]
    if len(exces) >= 3:
        v.append((58, "mauvais", "Les marathons te coûtent",
                  f"{len(exces)} jours à plus de {SESSION_MAX + 1} parties sur "
                  f"les 10 derniers. {SESSION_MAX} parties fraîches battent "
                  f"8 parties fatiguées — stop à 2 défaites de suite."))

    v.sort(key=lambda t: -t[0])
    return v[:5]


def rendu_conseil(pick, ennemis, bans, rows, demo=False, meta=None):
    meta = meta or {}
    mu = matchups(rows, pick) if pick else []
    forces = [m for m in mu if m[2] >= 55][:5]
    risques = [m for m in reversed(mu) if m[2] <= 45][:5]
    nem = nemesis(rows)

    def liste(items, vide):
        if not items:
            return f"<p class='note'>{vide}</p>"
        return "".join(f"<p class='mu'><b>{o}</b> "
                       f"<span class='mono'>{wr}%</span> "
                       f"<span class='n'>({n} parties)</span></p>"
                       for o, n, wr in items)

    face = ""
    if ennemis:
        tous = {o: (n, wr) for o, n, wr in matchups(rows, mini=1)}
        cartes_e = []
        for e in ennemis:
            tm = tier_meta(meta, e)
            tchip = f"<span class='lc-tier'>{tm[0]}</span>" if tm else ""
            if e in tous:
                n, wr = tous[e]
                cw = (C["teal"] if wr >= 55 else
                      C["blood"] if wr <= 45 else C["bone"])
                bil = (f"<span style='color:{cw};font-weight:600'>toi : "
                       f"{wr} %</span> <span class='lc-s'>sur {n} "
                       f"partie(s)</span>")
            else:
                bil = "<span class='lc-s'>jamais affronté (dans ta base)</span>"
            art = (f"https://ddragon.leagueoflegends.com/cdn/img/champion/"
                   f"loading/{e}_0.jpg")
            cartes_e.append(
                f"<div class='lc'>"
                f"<img src='{art}' alt='' loading='lazy' "
                f"onerror=\"this.style.visibility='hidden'\">"
                f"<div class='lc-voile'></div>{tchip}"
                f"<div class='lc-bas'><div class='lc-ch'>{e}</div>"
                f"<div class='lc-r'>{bil}</div></div></div>")
        face = ("<div class='panneau' style='margin-top:16px'>"
                "<h2>En face, déjà visibles</h2>"
                "<div class='mur-lobby'>" + "".join(cartes_e)
                + "</div></div>")

    stop = ""
    if pick:
        role = role_principal(rows)
        pool = pool_auto(rows)
        proto = classer(pick, role, pool, role)
        badge = {"ok": ("Titulaire — bon pick", "ok"),
                 "situ": ("Situationnel — vérifie la compo", "ok"),
                 "off": ("HORS POOL — tu es sûr ?", "alerte")}[
                     proto if proto != "autofill" else "ok"]
        tm = tier_meta(meta, pick)
        tier_l = (f"<p class='tierp'>{tm[0]} du patch "
                  f"{meta.get('patch', '')} · {tm[1]}</p>" if tm else "")
        pool_l = " · ".join(sorted(pool["tit"])) or "(base trop jeune)"
        situ_l = (" — situationnels : " + ", ".join(sorted(pool["situ"]))
                  if pool["situ"] else "")
        etat = (f"<p class='pick'>{pick}</p>{tier_l}"
                f"<p class='{badge[1]}'>{badge[0]}</p>"
                f"<p class='note'>Titulaires détectés : {pool_l}{situ_l} · "
                f"forçable dans config.json (&quot;pool&quot;)</p>")
        if proto == "off" and rush_cfg().get("actif"):
            n_pick = sum(1 for r in rows if r["champion"] == pick)
            stop = (f"<div class='stop'>🛑 <b>EN PLEIN RUSH</b> — {pick} est "
                    f"hors protocole ({n_pick} partie(s) dans ta base). "
                    f"Repick vers {pool_l} tant que c'est encore possible, "
                    f"sinon jeu safe maximum. Les découvertes vont en "
                    f"normal.</div>")
        lien = (f"<p class='note'><a href='https://op.gg/champions/"
                f"{pick.lower()}/build' target='_blank'>Build et counters "
                f"du patch (op.gg) →</a></p>")
    else:
        etat = "<p class='pick' style='color:var(--fog)'>En attente de ton pick…</p>"
        lien = ""

    nem_html = (f"<h2>Ban conseillé</h2><p class='mu'><b>{nem[0]}</b> — "
                f"ta némésis : <span class='mono'>{nem[2]}%</span> "
                f"<span class='n'>sur {nem[1]} parties</span></p>") if nem else ""
    bans_html = (f"<p class='note'>Déjà bannis : {', '.join(bans)}</p>"
                 if bans else "")
    rev_cle = abs(hash(f"{pick}|{','.join(ennemis or [])}|"
                       f"{','.join(bans or [])}"))
    maj_douce = "" if demo else SCRIPT_DOUX.replace("@MS@", "2500")
    bandeau = ("<div class='demo'>Aperçu de démonstration — en vrai, cette "
               "page se met à jour toute seule pendant ta champ select.</div>"
               if demo else "")
    hero_img = ""
    if pick:
        hero_img = ("<img class=\"fond\" src=\"https://ddragon."
                    "leagueoflegends.com/cdn/img/champion/splash/"
                    f"{pick}_0.jpg\" alt=\"\" "
                    "onerror=\"this.style.visibility='hidden'\">")
    draft = nem_html + bans_html + lien
    draft_p = (f"<div class='panneau' style='margin-top:16px'>{draft}</div>"
               if draft else "")
    return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Champ select — Autopsie</title>
<style>
@import url('https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=Inter:wght@400;600;700&family=JetBrains+Mono:wght@400;600&display=swap');
:root {{ --abyss:{C['abyss']}; --panel:{C['panel']}; --line:{C['line']};
  --bone:{C['bone']}; --fog:{C['fog']}; --gold:{C['gold']}; --teal:{C['teal']};
  --blood:{C['blood']}; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--abyss); color:var(--bone);
  font:14.5px/1.5 Inter, system-ui, sans-serif; padding:18px 20px 50px; }}
main {{ max-width:1240px; margin:0 auto; }}
.topbar {{ display:flex; align-items:center; gap:16px; margin-bottom:14px; }}
.brand {{ font:700 15px "Space Grotesk",system-ui,sans-serif;
  letter-spacing:.06em; }}
.brand b {{ color:var(--gold); }}
.t-etat {{ color:var(--gold); font:600 11px Inter,sans-serif;
  text-transform:uppercase; letter-spacing:.16em; }}
.t-temps {{ margin-left:auto; font-family:"JetBrains Mono",monospace;
  color:var(--fog); font-size:13px; }}
.hero {{ position:relative; border-radius:14px; overflow:hidden;
  border:1px solid var(--line); min-height:190px; margin-bottom:16px;
  background:var(--panel); display:flex; align-items:flex-end; }}
.hero img.fond {{ position:absolute; inset:0; width:100%; height:100%;
  object-fit:cover; object-position:center 18%; }}
.hero .voile {{ position:absolute; inset:0; background:
  linear-gradient(90deg, rgba(19,19,34,.94) 16%, rgba(19,19,34,.42) 55%,
  rgba(19,19,34,.18)),
  linear-gradient(0deg, rgba(19,19,34,.96), rgba(19,19,34,0) 62%); }}
.hero-in {{ position:relative; padding:16px 22px; }}
h2 {{ font:700 11px Inter,sans-serif; text-transform:uppercase;
  letter-spacing:.18em; margin:0 0 10px; color:var(--fog); }}
.mono {{ font-family:"JetBrains Mono", Consolas, monospace; }}
.pick {{ font-family:"Space Grotesk", system-ui, sans-serif; font-weight:700;
  font-size:34px; margin:4px 0 2px; letter-spacing:-.01em; }}
.mu {{ margin:5px 0; font-size:14px; }}
.n {{ color:var(--fog); font-size:12px; }}
.ok {{ color:var(--teal); margin:2px 0; font-weight:600; }}
.alerte {{ color:var(--blood); margin:2px 0; font-weight:700; }}
.note {{ color:var(--fog); margin:10px 0 0; font-size:12.5px; }}
a {{ color:var(--teal); }}
.panneau {{ background:var(--panel); border:1px solid var(--line);
  border-radius:14px; padding:16px 18px; }}
.deux {{ display:grid; grid-template-columns:1fr 1fr; gap:16px; }}
@media (max-width:980px) {{ .deux {{ grid-template-columns:1fr; }} }}
.mur-lobby {{ display:grid; grid-template-columns:repeat(5,1fr); gap:12px; }}
@media (max-width:1050px) {{ .mur-lobby {{ grid-template-columns:repeat(3,1fr); }} }}
@media (max-width:640px) {{ .mur-lobby {{ grid-template-columns:1fr 1fr; }} }}
.lc {{ position:relative; aspect-ratio:11/15; border-radius:11px;
  overflow:hidden; border:1px solid var(--line); background:#20203a; }}
.lc > img {{ position:absolute; inset:0; width:100%; height:100%;
  object-fit:cover; object-position:top; }}
.lc-voile {{ position:absolute; inset:0; background:linear-gradient(180deg,
  rgba(19,19,34,.05) 18%, rgba(19,19,34,.86) 62%, #131322 96%); }}
.lc-tier {{ position:absolute; top:8px; right:8px; font:600 9.5px
  "JetBrains Mono",monospace; color:var(--bone);
  background:rgba(19,19,34,.85); border:1px solid var(--line);
  padding:3px 6px; border-radius:4px; }}
.lc-bas {{ position:absolute; left:0; right:0; bottom:0;
  padding:9px 11px 10px; }}
.lc-ch {{ font:700 14.5px "Space Grotesk",sans-serif; }}
.lc-r {{ font-size:11px; margin-top:4px; line-height:1.45; }}
.lc-s {{ color:var(--fog); font-size:10.5px; font-weight:400; }}
.demo {{ background:#221a3a; border:1px solid var(--gold); color:#c9bfff;
  border-radius:6px; padding:8px 14px; margin-bottom:14px;
  font-size:13.5px; }}
.stop {{ background:#2a1522; border:2px solid var(--blood);
  color:var(--bone); border-radius:12px; padding:13px 17px; margin:0 0 14px;
  font-size:16px; line-height:1.5; }}
.stop b {{ color:var(--blood); }}
.tierp {{ color:var(--gold); margin:0 0 2px;
  font-family:"JetBrains Mono",monospace; font-size:13px; }}
footer {{ color:var(--fog); font-size:11.5px; margin-top:22px; }}
</style></head><body data-rev="{rev_cle}"><main>
<div class="topbar"><span class="brand">AUTOPSIE<b>.</b></span>
  <span class="t-etat">● Champ select</span>
  <span class="t-temps">tes chiffres, pas la moyenne mondiale</span></div>
{bandeau}
{stop}
<div class="hero">
  {hero_img}
  <div class="voile"></div>
  <div class="hero-in">{etat}</div>
</div>
<div class="deux">
  <div class="panneau"><h2>Adversaires qui te réussissent</h2>
    {liste(forces, "Pas encore assez de données — joue, la base grandit.")}
    <p class="note">Tes winrates contre eux quand tu joues ce pick — pas
    des suggestions de pick.</p></div>
  <div class="panneau"><h2>Adversaires qui te punissent</h2>
    {liste(risques, "Aucun matchup rouge connu avec ce pick.")}</div>
</div>
{face}{draft_p}
<footer>Lecture seule du client (LCU) · plus ta base de parties est
profonde, plus ces chiffres sont fiables.
{f"· Meta {meta.get('patch')} embarquée ({meta.get('maj', '')})" if meta.get('patch') else ""}</footer>
</main>{maj_douce}</body></html>"""


def profils_lobby(cfg, noms):
    """Le tableau de partie : rang SoloQ de chaque joueur du lobby, via TA
    clé Riot (≈ 2 requêtes par joueur, une seule fois par partie)."""
    key = cfg.get("api_key", "")
    out = {}
    for g, t in noms:
        try:
            acc = riot_get(
                f"https://{ROUTING}.api.riotgames.com/riot/account/v1/"
                f"accounts/by-riot-id/{urllib.parse.quote(g)}/"
                f"{urllib.parse.quote(t)}", key)
            if not acc:
                continue
            entries = riot_get(
                f"https://{PLATFORM}.api.riotgames.com/lol/league/v4/"
                f"entries/by-puuid/{acc['puuid']}", key) or []
            solo = next((e for e in entries
                         if e.get("queueType") == "RANKED_SOLO_5x5"), None)
            if solo:
                out[g] = solo
        except ApiKeyError:
            break
        except Exception:
            continue
    return out


TAGS_CACHE = BASE / "tags.json"


def charger_tags() -> dict:
    """championName -> classes Data Dragon (Tank, Mage, Assassin…)."""
    try:
        if TAGS_CACHE.exists():
            return json.loads(TAGS_CACHE.read_text(encoding="utf-8"))
        version = http_json(
            "https://ddragon.leagueoflegends.com/api/versions.json")[0]
        data = http_json(
            f"https://ddragon.leagueoflegends.com/cdn/{version}"
            f"/data/en_US/champion.json")["data"]
        table = {c["id"]: c.get("tags", []) for c in data.values()}
        TAGS_CACHE.write_text(json.dumps(table), encoding="utf-8")
        return table
    except Exception:
        return {}


# Les plans de victoire : TON pool d'abord, le reste par classe
PLANS_CHAMPION = {
    "Jinx": ["Survie d'abord : ton pic est à 3 objets — farm, ne force "
             "rien avant.",
             "Les fights gagnants sont GROUPÉS, autour des objectifs : "
             "Jinx nettoie les fights qui durent.",
             "Ne marche jamais en premier — un flash gardé = un fight "
             "gagné."],
    "Karthus": ["Farm les vagues ET la jungle libre : Karthus gagne à "
                "l'or par minute.",
                "Ta R à chaque fight de la carte, même à 3 000 unités — "
                "un œil sur la minimap en permanence.",
                "Mourir APRÈS avoir tout lâché, acceptable. Avant, jamais."],
    "Tristana": ["Ton pic est MID-GAME : joue les deux premiers objets "
                 "agressivement, c'est ta fenêtre.",
                 "Saute sur les recharges adverses, jamais dans deux "
                 "ennemis ou plus.",
                 "Chaque fight gagné = une tour : personne ne prend les "
                 "plates comme Trist."],
    "Vayne": ["Survis la lane — ton jeu commence à 25 minutes.",
              "Les tanks isolés sont TES proies : personne d'autre ne "
              "les fond.",
              "Flanc discret en fight — jamais la face avant."],
    "Annie": ["Stun chargé = zone interdite pour eux : fais-le peser.",
              "One-shot ce qui saute sur toi — et garde Tibbers pour le "
              "peel si leur compo plonge."],
}
PLANS_CLASSE = {
    "Marksman": ["Survis la phase de lane : un ADC gagne à l'échelle, pas "
                 "au coin-flip.",
                 "Toujours derrière le front : les DPS continus gagnent "
                 "les fights, pas les highlights."],
    "Mage": ["Gagne les zones au poke AVANT que l'objectif spawn.",
             "Tes recharges décident des fights : n'engage jamais à vide."],
    "Assassin": ["Cherche les isolés — jamais le 5v5 de face.",
                 "Ta fenêtre s'ouvre quand leurs sorts clés sont brûlés."],
    "Tank": ["Engage quand TES carries sont en position, pas avant.",
             "Échanger ta mort contre deux des leurs est un bon marché."],
    "Fighter": ["Prends la carte en splitpush : force-les à venir à toi.",
                "Rejoins les fights par le flanc, jamais par la porte "
                "d'entrée."],
    "Support": ["La vision AVANT chaque objectif : c'est ton lane phase "
                "à toi.",
                "Ton peel vaut plus qu'un engage héroïque : colle ton "
                "carry."],
}


def conditions_victoire(champ, tags_table, ennemis_l):
    """2 à 4 conditions de victoire : ton champion + leur composition."""
    base = PLANS_CHAMPION.get(champ)
    if not base:
        classe = ((tags_table.get(champ) or ["Marksman"]) + ["Marksman"])[0]
        base = PLANS_CLASSE.get(classe, PLANS_CLASSE["Marksman"])
    lignes = list(base)
    etags = [t_ for p in ennemis_l
             for t_ in (tags_table.get(p.get("championName", "")) or [])]
    if etags.count("Tank") >= 2:
        lignes.append(f"{etags.count('Tank')} tanks en face : les dégâts "
                      f"%PV passent devant tout dans ton build.")
    if etags.count("Assassin") >= 2:
        lignes.append("Deux assassins ou plus : l'escape se garde, et "
                      "QSS/Sablier se réfléchissent dès maintenant.")
    if etags.count("Mage") >= 3:
        lignes.append("Compo poke : ne tanke rien gratuitement — fights "
                      "courts, sur leurs temps morts.")
    return lignes[:4]


def plan_lane(vtags):
    """Le plan de lane face au vis-à-vis, par classe."""
    if "Assassin" in vtags:
        return ("Assassin en face : l'escape se garde, et on trade quand "
                "ses sorts sont en recharge.")
    if "Tank" in vtags:
        return ("Engage en face : la vision fait le travail — jamais de "
                "trade collé à la vague.")
    if "Mage" in vtags:
        return ("Poke en face : rien ne se tanke gratuitement — échanges "
                "courts sur ses temps morts.")
    if "Marksman" in vtags:
        return ("Duel d'ADC : trade sur SES recharges, et respecte les "
                "niveaux 2 et 6.")
    if "Support" in vtags:
        return "Surveille ses roams : un ping suffit à sauver la mid."
    return "Lane standard : le farm d'abord, les kills viennent seuls."


def rendu_ingame(data, cib, profils=None, rows=None, meta=None, tags=None):
    """Le compagnon IN-GAME, en colonne verticale : tes KPI, ton
    VIS-À-VIS, les CONDITIONS DE VICTOIRE, et les deux équipes avec
    rangs — à docker à côté du jeu, façon Porofessor."""
    tags = tags or {}
    gd = data.get("gameData", {}) or {}
    t = int(gd.get("gameTime", 0) or 0)
    ap = data.get("activePlayer", {}) or {}
    nom = ap.get("riotIdGameName") or ap.get("summonerName") or ""
    moi = {}
    for p in data.get("allPlayers", []) or []:
        pn = p.get("riotIdGameName") or p.get("summonerName") or ""
        if pn and (pn == nom or (nom and pn.split("#")[0] == nom.split("#")[0])):
            moi = p
            break
    sc = moi.get("scores", {}) or {}
    k, d, a = sc.get("kills", 0), sc.get("deaths", 0), sc.get("assists", 0)
    cs = sc.get("creepScore", 0)
    eq = moi.get("team")
    tk = sum(((p.get("scores") or {}).get("kills", 0))
             for p in (data.get("allPlayers") or []) if p.get("team") == eq)
    kp = round(100 * (k + a) / tk) if tk else None
    csm = round(cs / max(t / 60.0, 1), 1) if t > 180 else None
    champ = moi.get("championName", "")
    cd, ccs, ckp = cib["deaths"], cib["cs_min"], cib["kp"]

    if d > cd:
        consigne, ccol = ("Contrat des morts dépassé — plus UNE mort "
                          "gratuite. Joue derrière, finis proprement."), C["blood"]
    elif d == int(cd):
        consigne, ccol = ("Dernière vie du contrat — chaque mort doit "
                          "acheter un objectif, rien d'autre."), C["gold"]
    elif ccs and csm is not None and csm < ccs - 0.8 and t > 600:
        consigne, ccol = (f"Farm en retard ({fnum(csm)} cs/min) — rattrape "
                          f"entre les fights : une vague vaut un kill."), C["gold"]
    else:
        consigne, ccol = "Dans le contrat — continue exactement comme ça.", C["teal"]

    def tuile(label, val, sous, col):
        return (f"<div class='carte'><p class='k-l'>{label}</p>"
                f"<p class='k-v' style='color:{col}'>{val}</p>"
                f"<p class='k-c'>{sous}</p></div>")
    morts_col = (C["teal"] if d < cd else
                 C["gold"] if d == int(cd) else C["blood"])
    cs_col = (C["fog"] if csm is None or not ccs else
              C["teal"] if csm >= ccs else C["blood"])
    kp_col = (C["fog"] if kp is None else
              C["teal"] if kp >= ckp else C["blood"])

    mu = {}
    if rows:
        mu = {o: (n_, wr_) for o, n_, wr_ in matchups(rows, mini=1)}
    allies_l = [p for p in data.get("allPlayers", []) or []
                if p.get("team") == eq]
    ennemis_l = [p for p in data.get("allPlayers", []) or []
                 if p.get("team") != eq]

    # TON VIS-À-VIS -------------------------------------------------------
    ma_pos = (moi.get("position") or "").upper()
    vis = None
    if ma_pos:
        vis = next((p for p in ennemis_l
                    if (p.get("position") or "").upper() == ma_pos), None)
    if vis is None and tags and "Marksman" in (tags.get(champ) or []):
        vis = next((p for p in ennemis_l
                    if "Marksman" in (tags.get(p.get("championName", ""))
                                      or [])), None)
    vis_html = ""
    if vis is not None:
        vch = vis.get("championName", "") or "?"
        vg = vis.get("riotIdGameName") or vis.get("summonerName") or "?"
        vsc = vis.get("scores") or {}
        vpr = (profils or {}).get(vg)
        if vpr:
            vt = vpr.get("tier", "")
            vcol = couleur_rang(vt)
            vw, vl = vpr.get("wins", 0), vpr.get("losses", 0)
            vr = (f"<span style='color:{vcol}'>{TIERS_FR.get(vt, vt)} "
                  f"{DIVS_FR.get(vpr.get('rank', ''), '')} · "
                  f"{vpr.get('leaguePoints', 0)} LP"
                  f"{' 🔥' if vpr.get('hotStreak') else ''}</span>"
                  f" · {round(100 * vw / max(1, vw + vl))} % saison "
                  f"<span class='n'>({vw + vl} p.)</span>")
        else:
            vr = "<span class='n'>rang : … (~30 s)</span>"
        m = mu.get(vch)
        if m:
            cm = (C["teal"] if m[1] >= 55 else
                  C["blood"] if m[1] <= 45 else C["bone"])
            hist = (f"<span style='color:{cm};font-weight:600'>toi : "
                    f"{m[1]} % contre lui ({m[0]} parties)</span>")
        else:
            hist = "<span class='n'>jamais affronté (dans ta base)</span>"
        tm_ = tier_meta(meta or {}, vch)
        tmx = f" · <span class='n'>{tm_[0]}</span>" if tm_ else ""
        vis_html = f"""
<h2>Ton vis-à-vis</h2>
<div class="vis">
  <img class="vis-img" alt="" loading="lazy"
    src="https://ddragon.leagueoflegends.com/cdn/img/champion/loading/{vch}_0.jpg"
    onerror="this.style.visibility='hidden'">
  <div class="vis-d">
    <p class="vis-c">{vch} <span class="n">— {vg}</span></p>
    <p class="vis-l">{vr}</p>
    <p class="vis-l">{hist}{tmx}</p>
    <p class="vis-l mono">{vsc.get('kills', 0)}/{vsc.get('deaths', 0)}/{vsc.get('assists', 0)} · {vsc.get('creepScore', 0)} cs</p>
    <p class="vis-p">{plan_lane(tags.get(vch) or [])}</p>
  </div>
</div>"""

    # CONDITIONS DE VICTOIRE ----------------------------------------------
    conds = conditions_victoire(champ, tags, ennemis_l) if champ else []
    conds_html = ""
    if conds:
        conds_html = ("<h2>Conditions de victoire</h2><div class='conds'>"
                      + "".join(f"<p class='cond'><span>◆</span> {c_}</p>"
                                for c_ in conds) + "</div>")

    # LE LOBBY — mur de cartes champions, 2 rangées de 5 --------------------
    vis_nom = ((vis or {}).get("riotIdGameName")
               or (vis or {}).get("summonerName") or None)

    def carte_j(p, ennemi):
        g = p.get("riotIdGameName") or p.get("summonerName") or "?"
        ch = p.get("championName", "") or "?"
        sc_ = p.get("scores") or {}
        kda = (f"{sc_.get('kills', 0)}/{sc_.get('deaths', 0)}/"
               f"{sc_.get('assists', 0)}")
        est_moi = bool(nom and g.split("#")[0] == nom.split("#")[0])
        est_vis = bool(ennemi and vis_nom and g == vis_nom)
        pr = (profils or {}).get(g)
        if pr:
            t_ = pr.get("tier", "")
            col = couleur_rang(t_)
            w_, l_ = pr.get("wins", 0), pr.get("losses", 0)
            rang = (f"<span style='color:{col};font-weight:600'>"
                    f"{TIERS_FR.get(t_, t_)} "
                    f"{DIVS_FR.get(pr.get('rank', ''), '')} · "
                    f"{pr.get('leaguePoints', 0)} LP"
                    f"{' 🔥' if pr.get('hotStreak') else ''}</span>"
                    f"<span class='lc-s'>"
                    f"{round(100 * w_ / max(1, w_ + l_))} % saison "
                    f"({w_ + l_} p.)</span>")
        else:
            rang = "<span class='lc-s'>rang : … (~30 s)</span>"
        extra = ""
        if ennemi:
            m = mu.get(ch)
            if m:
                cm = (C["teal"] if m[1] >= 55 else
                      C["blood"] if m[1] <= 45 else C["bone"])
                extra = (f"<span class='lc-m' style='color:{cm}'>toi : "
                         f"{m[1]} % ({m[0]} p.)</span>")
            else:
                extra = "<span class='lc-m lc-s'>jamais affronté</span>"
        tm_ = tier_meta(meta or {}, ch)
        badge_t = f"<span class='lc-tier'>{tm_[0]}</span>" if tm_ else ""
        chip = ("<span class='lc-chip lc-c-toi'>TOI</span>" if est_moi else
                "<span class='lc-chip'>VIS-À-VIS</span>" if est_vis else "")
        kl = " lc-moi" if est_moi else (" lc-vis" if est_vis else "")
        art = (f"https://ddragon.leagueoflegends.com/cdn/img/champion/"
               f"loading/{ch}_0.jpg")
        return (f"<div class='lc{kl}'>"
                f"<img src='{art}' alt='' loading='lazy' "
                f"onerror=\"this.style.visibility='hidden'\">"
                f"<div class='lc-voile'></div>{chip}{badge_t}"
                f"<div class='lc-bas'>"
                f"<div class='lc-ch'>{ch}</div>"
                f"<div class='lc-j'>{g}</div>"
                f"<div class='lc-r'>{rang}</div>{extra}"
                f"<div class='lc-kda mono'>{kda} · "
                f"{sc_.get('creepScore', 0)} cs</div>"
                f"</div></div>")

    equipes = ""
    if allies_l or ennemis_l:
        note_p = ("" if profils else
                  "<p class='note'>Les rangs du lobby arrivent ~30 s après "
                  "le début de la partie.</p>")
        equipes = ("<div class='panneau' style='margin-top:16px'>"
                   "<h2>En face</h2><div class='mur-lobby'>"
                   + "".join(carte_j(p, True) for p in ennemis_l)
                   + "</div><h2 style='margin-top:18px'>Ton équipe</h2>"
                   + "<div class='mur-lobby'>"
                   + "".join(carte_j(p, False) for p in allies_l)
                   + "</div>" + note_p + "</div>")

    hero_img = ""
    if champ:
        hero_img = ("<img class=\"fond\" src=\"https://ddragon."
                    "leagueoflegends.com/cdn/img/champion/splash/"
                    f"{champ}_0.jpg\" alt=\"\" "
                    "onerror=\"this.style.visibility='hidden'\">")

    return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>En partie — Autopsie</title>
<style>
@import url('https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=Inter:wght@400;600;700&family=JetBrains+Mono:wght@400;600&display=swap');
:root {{ --abyss:{C['abyss']}; --panel:{C['panel']}; --line:{C['line']};
  --bone:{C['bone']}; --fog:{C['fog']}; --gold:{C['gold']}; --teal:{C['teal']};
  --blood:{C['blood']}; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--abyss); color:var(--bone);
  font:14.5px/1.5 Inter, system-ui, sans-serif; padding:18px 20px 50px; }}
main {{ max-width:1240px; margin:0 auto; }}
.topbar {{ display:flex; align-items:center; gap:16px; margin-bottom:14px; }}
.brand {{ font:700 15px "Space Grotesk",system-ui,sans-serif;
  letter-spacing:.06em; }}
.brand b {{ color:var(--gold); }}
.t-etat {{ color:var(--teal); font:600 11px Inter,sans-serif;
  text-transform:uppercase; letter-spacing:.16em; }}
.t-temps {{ margin-left:auto; font-family:"JetBrains Mono",monospace;
  color:var(--fog); font-size:13px; }}
.hero {{ position:relative; border-radius:14px; overflow:hidden;
  border:1px solid var(--line); min-height:170px; margin-bottom:16px;
  background:var(--panel); display:flex; align-items:flex-end; }}
.hero img.fond {{ position:absolute; inset:0; width:100%; height:100%;
  object-fit:cover; object-position:center 18%; }}
.hero .voile {{ position:absolute; inset:0; background:
  linear-gradient(90deg, rgba(19,19,34,.94) 16%, rgba(19,19,34,.42) 55%,
  rgba(19,19,34,.18)),
  linear-gradient(0deg, rgba(19,19,34,.96), rgba(19,19,34,0) 62%); }}
.hero-in {{ position:relative; padding:18px 22px; }}
h1 {{ font-family:"Space Grotesk",system-ui,sans-serif; font-weight:700;
  font-size:31px; margin:0 0 4px; letter-spacing:-.01em; }}
h1 b {{ color:var(--gold); font-weight:700; }}
.consigne {{ margin:0; font-size:15px; line-height:1.5; max-width:760px; }}
h2 {{ font:700 11px Inter,sans-serif; text-transform:uppercase;
  letter-spacing:.18em; color:var(--fog); margin:0 0 10px; }}
.mono {{ font-family:"JetBrains Mono", Consolas, monospace; }}
.n {{ color:var(--fog); font-size:11.5px; }}
.grille {{ display:grid; grid-template-columns:repeat(4,1fr); gap:12px; }}
@media (max-width:860px) {{ .grille {{ grid-template-columns:1fr 1fr; }} }}
.carte {{ background:var(--panel); border:1px solid var(--line);
  border-radius:12px; padding:12px 14px; }}
.k-l {{ margin:0; color:var(--fog); font-size:10px; text-transform:uppercase;
  letter-spacing:.12em; }}
.k-v {{ margin:3px 0 0; font-family:"JetBrains Mono",monospace;
  font-size:26px; font-weight:600; }}
.k-c {{ margin:1px 0 0; color:var(--fog); font-size:10.5px; }}
.panneau {{ background:var(--panel); border:1px solid var(--line);
  border-radius:14px; padding:16px 18px; }}
.mur-lobby {{ display:grid; grid-template-columns:repeat(5,1fr); gap:12px; }}
@media (max-width:1050px) {{ .mur-lobby {{ grid-template-columns:repeat(3,1fr); }} }}
@media (max-width:640px) {{ .mur-lobby {{ grid-template-columns:1fr 1fr; }} }}
.lc {{ position:relative; aspect-ratio:11/15; border-radius:11px;
  overflow:hidden; border:1px solid var(--line); background:#20203a; }}
.lc > img {{ position:absolute; inset:0; width:100%; height:100%;
  object-fit:cover; object-position:top; }}
.lc-voile {{ position:absolute; inset:0; background:linear-gradient(180deg,
  rgba(19,19,34,.05) 18%, rgba(19,19,34,.86) 62%, #131322 96%); }}
.lc-moi {{ border-color:var(--teal); box-shadow:0 0 0 1px var(--teal) inset; }}
.lc-vis {{ border-color:var(--gold); box-shadow:0 0 0 1px var(--gold) inset; }}
.lc-chip {{ position:absolute; top:8px; left:8px; font:700 9px
  "Space Grotesk",sans-serif; letter-spacing:.13em; color:var(--gold);
  border:1px solid var(--gold); background:rgba(19,19,34,.85);
  padding:3px 7px; border-radius:4px; }}
.lc-c-toi {{ color:var(--teal); border-color:var(--teal); }}
.lc-tier {{ position:absolute; top:8px; right:8px; font:600 9.5px
  "JetBrains Mono",monospace; color:var(--bone);
  background:rgba(19,19,34,.85); border:1px solid var(--line);
  padding:3px 6px; border-radius:4px; }}
.lc-bas {{ position:absolute; left:0; right:0; bottom:0;
  padding:9px 11px 10px; }}
.lc-ch {{ font:700 14.5px "Space Grotesk",sans-serif; }}
.lc-j {{ color:var(--fog); font-size:10.5px; white-space:nowrap;
  overflow:hidden; text-overflow:ellipsis; }}
.lc-r {{ font-size:11px; margin-top:4px; line-height:1.45; }}
.lc-s {{ display:block; color:var(--fog); font-size:10.5px;
  font-weight:400; }}
.lc-m {{ display:block; font-size:11px; font-weight:600; margin-top:2px; }}
.lc-kda {{ color:var(--fog); font-size:10.5px; margin-top:3px; }}
.deux {{ display:grid; grid-template-columns:1fr 1fr; gap:16px;
  margin-top:16px; }}
@media (max-width:980px) {{ .deux {{ grid-template-columns:1fr; }} }}
.vis {{ display:flex; background:rgba(255,255,255,.015);
  border:1px solid {C['gold']}55; border-radius:12px; overflow:hidden; }}
.vis-img {{ width:112px; object-fit:cover; object-position:top;
  background:#20203a; flex:none; }}
.vis-d {{ padding:12px 14px; min-width:0; }}
.vis-c {{ margin:0; font:700 17px "Space Grotesk", system-ui, sans-serif; }}
.vis-l {{ margin:5px 0 0; font-size:13px; }}
.vis-p {{ margin:10px 0 2px; font-size:13px; line-height:1.55;
  border-left:3px solid {C['gold']}; padding-left:9px; }}
.conds {{ background:rgba(255,255,255,.015); border:1px solid var(--line);
  border-radius:12px; padding:12px 15px; }}
.cond {{ margin:7px 0; font-size:13.5px; line-height:1.55; }}
.cond span {{ color:var(--gold); margin-right:6px; }}
.note {{ color:var(--fog); font-size:12px; margin-top:12px; }}
footer {{ color:var(--fog); font-size:11.5px; margin-top:22px; }}
</style></head><body data-rev="{t}"><main>
<div class="topbar"><span class="brand">AUTOPSIE<b>.</b></span>
  <span class="t-etat">● En partie</span>
  <span class="t-temps">{t // 60}:{t % 60:02d} · mise à jour douce</span></div>

<div class="hero">
  {hero_img}
  <div class="voile"></div>
  <div class="hero-in">
    <h1>{champ or 'Ta game'} <b>· en direct</b></h1>
    <p class="consigne"><b style="color:{ccol}">Consigne —</b> {consigne}</p>
  </div>
</div>

<div class="grille">
  {tuile("Morts", f"{d}<span style='font-size:15px;color:var(--fog)'>/{fnum(cd)}</span>", "le contrat", morts_col)}
  {tuile("CS / min", fnum(csm) if csm is not None else "—", f"cible ≥ {fnum(ccs)}" if ccs else "pas de cible", cs_col)}
  {tuile("Participation", f"{kp}%" if kp is not None else "—", f"cible ≥ {fnum(ckp)}%", kp_col)}
  {tuile("K/D/A", f"{k}/{d}/{a}", "en direct", C["bone"])}
</div>

{equipes}

<div class="deux">
  <div class="panneau">{vis_html or "<h2>Ton vis-à-vis</h2><p class='n'>Pas encore identifié — il apparaîtra dès que les positions sont connues.</p>"}</div>
  <div class="panneau">{conds_html or "<h2>Conditions de victoire</h2><p class='n'>En attente de ton champion…</p>"}</div>
</div>

<footer>Live Client Data API (lecture seule, officielle Riot) · rangs du
lobby via ta clé · le verdict complet tombe au dashboard après la
partie.</footer>
</main>{SCRIPT_DOUX.replace("@MS@", "4000")}</body></html>"""


def dossier_coach(conn, rows, agg, rank, campagne, pool, cib):
    """Le dossier du jour, compact : tout ce qu'un coach doit savoir pour
    parler de CE cas précis. À coller à Claude, ou envoyé à l'API."""
    r = rush_cfg()
    rd = (campagne or {}).get("rush_depart") or {}
    peak = (campagne or {}).get("peak") or {}
    L = [f"# Dossier coach — {datetime.now():%d.%m.%Y %H:%M}", ""]
    if rank:
        L.append(f"Rang : {TIERS_FR.get(rank.get('tier', ''), '?')} "
                 f"{DIVS_FR.get(rank.get('rank', ''), '')} · "
                 f"{rank.get('leaguePoints', 0)} LP "
                 f"({rank.get('wins', '?')}V-{rank.get('losses', '?')}D saison)")
    if r.get("actif"):
        L.append(f"Campagne ({r.get('type', 'palier')}) : objectif "
                 f"{r.get('objectif') or 'palier supérieur'} avant le "
                 f"{r.get('fin', '?')}"
                 + (f" · départ {rd.get('txt', '?')} le {rd.get('date', '?')}"
                    if rd else ""))
    if peak.get("txt"):
        L.append(f"Record saison : {peak['txt']}")
    L += ["", f"## 20 dernières : WR {agg['r20_wr']}% (saison {agg['wr']}%) · "
          f"morts {fnum(agg['r20_deaths']) if agg['r20_deaths'] is not None else '—'} "
          f"(cible ≤ {fnum(cib['deaths'])}) · CS/min "
          f"{fnum(agg['r20_cs']) if agg['r20_cs'] is not None else '—'}"
          + (f" (cible ≥ {fnum(cib['cs_min'])})" if cib['cs_min'] else "")
          + f" · KP {fnum(agg['r20_kp']) if agg['r20_kp'] is not None else '—'}% "
          f"(cible ≥ {fnum(cib['kp'])}%)", "", "## 12 dernières parties"]
    for x in rows[-12:]:
        L.append(f"- {x['dt']:%d.%m %H:%M} · {x['champion']} · "
                 f"{'V' if x['win'] else 'D'} · {x['kills']}/{x['deaths']}/"
                 f"{x['assists']} · {fnum(x['cs_min'])} cs/min · "
                 f"{fnum(x['kp'])}% KP"
                 + (f" · vs {x['opp_adc']}" if x.get("opp_adc") else ""))
    L += ["", "## Par champion (plus joués)"]
    for c, n, wr, d_, cs_, kp_ in agg["champs"][:6]:
        statut = ("titulaire" if c in pool["tit"] else
                  "situationnel" if c in pool["situ"] else "hors pool")
        L.append(f"- {c} : {n} parties · {wr}% · {fnum(d_)} morts · {statut}")
    duos = compagnons(conn, rows)
    if duos:
        L += ["", "## Duos (coéquipiers récurrents)"]
        for cd_ in duos:
            L.append(f"- {cd_['nom']} : {cd_['n']} ensemble · "
                     f"{cd_['wr_avec']}% avec / {cd_['wr_sans']}% sans")
    gros = [(h, wr, n) for h, wr, n in agg["heures"] if n >= 6]
    if gros:
        best = max(gros, key=lambda x: x[1])
        pire = min(gros, key=lambda x: x[1])
        L += ["", f"## Horaires : meilleur {best[0]}h ({best[1]}% sur "
              f"{best[2]}) · pire {pire[0]}h ({pire[1]}% sur {pire[2]})"]
    v = verdict_coach(rows, agg, pool, cib, rank, duos)
    if v:
        L += ["", "## Signaux du moteur d'analyse"]
        for _, cls, titre, texte in v:
            L.append(f"- [{cls}] {titre} — {texte}")
    pol = police_live(conn, rows, pool, agg["role"])
    if pol:
        L += ["", "## Alertes du jour (police du rush)"]
        for _, t1, t2 in pol:
            L.append(f"- {t1} — {t2}")
    L += ["", f"Aujourd'hui : {agg['auj']} partie(s) jouée(s)."]
    return "\n".join(L)


PROMPT_COACH = (
    "Tu es LE COACH d'Autopsie, le coach personnel League of Legends du "
    "joueur. On te donne son dossier du jour : objectif de campagne, parties "
    "récentes, stats face à ses cibles, duos, signaux et alertes. Écris-lui "
    "LE MOT DU COACH : 120 à 180 mots, en français, au tutoiement, direct et "
    "chaleureux. Règles absolues : appuie-toi sur les chiffres précis du "
    "dossier et cite-les ; identifie LE problème n°1 du moment et UNE chose "
    "à souligner en bien ; zéro généralité (« joue mieux », « reste "
    "positif » : interdits) ; pas de liste à puces, du texte ; si une "
    "pratique contre-productive apparaît (hors pool, duo négatif, budget "
    "explosé, heures rouges), nomme-la sans détour ; termine par LA consigne "
    "unique de la prochaine session, concrète et vérifiable.")


def mot_du_coach_ia(cfg, dossier):
    """Un verdict rédigé, unique, via l'API Anthropic (clé du joueur).
    Rend le texte, ou None (pas de clé / réseau / API)."""
    key = (cfg.get("claude_api_key") or "").strip()
    if not key:
        return None
    corps = json.dumps({
        "model": cfg.get("claude_model", "claude-haiku-4-5"),
        "max_tokens": 400,
        "system": PROMPT_COACH,
        "messages": [{"role": "user", "content": dossier}],
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=corps,
        headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                 "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            rep = json.loads(resp.read().decode("utf-8"))
        txt = "".join(b.get("text", "") for b in rep.get("content", [])).strip()
        return txt or None
    except urllib.error.HTTPError as e:
        print(f"   (coach IA : API Anthropic a répondu {e.code} — "
              f"vérifie claude_api_key dans config.json)")
    except Exception as e:
        print(f"   (coach IA indisponible : {e})")
    return None


PROMPT_BILAN = (
    "Tu es LE COACH d'Autopsie. On te donne le rapport complet d'une "
    "session SoloQ du joueur : chaque partie avec les scores des 10 "
    "joueurs, ses contrats (morts, CS/min), les fautes de protocole "
    "détectées, son rang et l'état de sa campagne. Écris L'ANALYSE DE "
    "SESSION : 200 à 320 mots, en français, au tutoiement, direct, "
    "chaleureux, zéro flatterie vide. Structure en 4 temps, sans "
    "titres : 1) la lecture d'ensemble en deux phrases ; 2) le fil des "
    "parties — ce que les chiffres prouvent (loteries vs parties "
    "jouables, sa part à lui dans chaque), en citant des scores "
    "précis ; 3) les fautes ET les bonnes choses, nommées sans "
    "détour ; 4) LA prescription de la prochaine session, concrète et "
    "vérifiable. Interdits : généralités, inventions, listes à "
    "puces. Ne cite que des chiffres présents dans le rapport.")


PROMPT_AUTOPSIE = (
    "Tu es un joueur Master qui vient de regarder la partie d'un "
    "joueur Émeraude, et tu as COMPRIS la partie entière. On te donne "
    "l'autopsie chiffrée : le film par phases (lane à 10 min, or "
    "d'équipe à 10/20/fin), les bascules (swing d'or, shutdowns "
    "donnés/pris, objectif en jeu ou non, niveaux des deux équipes, "
    "s'il est mort dedans), et ses morts positionnées. Écris LA REVUE "
    "DE GAME : 240 à 360 mots, français, tutoiement, direct, zéro "
    "flatterie. Raconte d'abord ce qui s'est vraiment passé en 3-4 "
    "phrases (le film : qui a gagné quelle phase et pourquoi) ; puis "
    "les 2-3 bascules décisives, une par une — minute, chiffres, "
    "enjeu, et pour chacune LA LIGNE MASTER : ce qu'un Master fait à "
    "sa place (céder la zone, garder le Flash, convertir vers tel "
    "objectif, reset avant le spawn) ; puis LE pattern que cette game "
    "révèle ; et LA consigne unique pour la prochaine. Le but n'est "
    "pas de juger : c'est qu'il s'améliore. Interdits : généralités, "
    "inventions. Ne cite que les chiffres fournis.")


def bilan_ia(cfg, rapport, systeme=None):
    """L'analyse rédigée via l'API Anthropic. On prend le temps qu'il
    faut : mieux vaut attendre qu'expédier."""
    key = (cfg.get("claude_api_key") or "").strip()
    if not key:
        return None
    corps = json.dumps({
        "model": cfg.get("claude_model", "claude-haiku-4-5"),
        "max_tokens": 700,
        "system": systeme or PROMPT_BILAN,
        "messages": [{"role": "user", "content": rapport}],
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=corps,
        headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                 "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            rep = json.loads(resp.read().decode("utf-8"))
        return ("".join(b.get("text", "")
                        for b in rep.get("content", [])).strip() or None)
    except Exception as e:
        print(f"   (analyse IA indisponible : {e})")
        return None


def generer_mot(conn, cfg, motif):
    """Fabrique le dossier, demande le mot du coach, le stocke et prévient.
    Garde-fous : clé requise, 3 mots par jour maximum."""
    if not (cfg.get("claude_api_key") or "").strip():
        return
    jour = str(date.today())
    compteur = meta_get(conn, "mot_ia_n") or {}
    deja = compteur.get("n", 0) if compteur.get("date") == jour else 0
    if deja >= 3:
        return
    rows = fetch_rows(conn)
    if not rows:
        return
    agg = aggregats(rows)
    rank = meta_get(conn, "rank")
    campagne = {"baseline": meta_get(conn, "baseline"),
                "peak": meta_get(conn, "peak"),
                "rush_depart": meta_get(conn, "rush_depart"),
                "jours_abs": meta_get(conn, "abs_par_jour"),
                "compte": meta_get(conn, "riot_id")}
    pool = pool_auto(rows)
    cib = cibles_pour(agg["role"], (rank or {}).get("tier"))
    dossier = (f"[Contexte immédiat : {motif}]\n\n"
               + dossier_coach(conn, rows, agg, rank, campagne, pool, cib))
    meta_set(conn, "mot_ia_mid", rows[-1]["match_id"])   # un essai par session
    txt = mot_du_coach_ia(cfg, dossier)
    if not txt:
        return
    meta_set(conn, "mot_ia", {"date": jour, "txt": txt,
                              "modele": cfg.get("claude_model",
                                                "claude-haiku-4-5")})
    meta_set(conn, "mot_ia_n", {"date": jour, "n": deja + 1})
    regen(conn)
    toast("Le coach a un mot pour toi",
          txt[:110].rstrip() + "… — la suite en tête du dashboard.")


# ----------------------------------------------------------------------------
# Synchro profonde : construit l'historique des matchups (sans timelines)
# ----------------------------------------------------------------------------
def deep_sync(conn, cfg, total):
    key = cfg["api_key"]
    puuid = meta_get(conn, "puuid")
    if not puuid:
        print("Lance d'abord une synchro normale (python autopsie.py).")
        return
    # 1) réparer les parties déjà en base sans adversaire enregistré
    manquants = [m for (m,) in conn.execute(
        "SELECT match_id FROM matches WHERE opp_adc IS NULL OR match_id "
        "NOT IN (SELECT DISTINCT match_id FROM allies)")]
    if manquants:
        print(f"Réparation de {len(manquants)} partie(s) sans matchup "
              f"ou sans coéquipiers…")
    for mid in manquants:
        m = riot_get(f"https://{ROUTING}.api.riotgames.com/lol/match/v5/matches/{mid}", key)
        if not m:
            continue
        info = m["info"]
        me = next(p for p in info["participants"] if p["puuid"] == puuid)

        def _opp(role):
            return next((p["championName"] for p in info["participants"]
                         if p["teamId"] != me["teamId"]
                         and (p.get("teamPosition") or p.get("individualPosition")) == role),
                        None)
        conn.execute("UPDATE matches SET opp_adc=?, opp_supp=? WHERE match_id=?",
                     (_opp("BOTTOM"), _opp("UTILITY"), mid))
        conn.execute("DELETE FROM allies WHERE match_id=?", (mid,))
        for p in info["participants"]:
            if p["teamId"] == me["teamId"] and p["puuid"] != puuid:
                g = p.get("riotIdGameName") or p.get("summonerName") or "?"
                t = p.get("riotIdTagline") or ""
                conn.execute("INSERT INTO allies VALUES(?,?,?,?)",
                             (mid, p["puuid"], f"{g}#{t}" if t else g,
                              p["championName"]))
        conn.commit()
    # 2) remonter l'historique par pages de 100
    known = {r[0] for r in conn.execute("SELECT match_id FROM matches")}
    ajoutes, start = 0, 0
    while start < total:
        page = riot_get(
            f"https://{ROUTING}.api.riotgames.com/lol/match/v5/matches/"
            f"by-puuid/{puuid}/ids?queue={QUEUE_SOLO}&start={start}&count=100",
            key) or []
        if not page:
            break
        anciens = [m for m in page if m not in known]
        print(f"Page {start}-{start + len(page)} : {len(anciens)} partie(s) à récupérer")
        for mid in anciens:
            m = riot_get(f"https://{ROUTING}.api.riotgames.com/lol/match/v5/matches/{mid}", key)
            if not m:
                continue
            info = m["info"]
            me = next(p for p in info["participants"] if p["puuid"] == puuid)
            dur = info.get("gameDuration", 0)
            team_kills = sum(p["kills"] for p in info["participants"]
                             if p["teamId"] == me["teamId"]) or 1
            cs = me.get("totalMinionsKilled", 0) + me.get("neutralMinionsKilled", 0)
            pos = me.get("teamPosition") or me.get("individualPosition") or ""

            def _opp(role):
                return next((p["championName"] for p in info["participants"]
                             if p["teamId"] != me["teamId"]
                             and (p.get("teamPosition") or p.get("individualPosition")) == role),
                            None)
            conn.execute(
                "INSERT OR REPLACE INTO matches VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, info["gameStartTimestamp"], dur, me["championName"],
                 int(me["win"]), me["kills"], me["deaths"], me["assists"],
                 cs, round(cs / max(dur / 60, 1), 2),
                 round(100 * (me["kills"] + me["assists"]) / team_kills, 1),
                 pos, int(dur < 300), "",
                 info.get("queueId", QUEUE_SOLO), _opp("BOTTOM"), _opp("UTILITY")))
            conn.execute("DELETE FROM allies WHERE match_id=?", (mid,))
            for p in info["participants"]:
                if p["teamId"] == me["teamId"] and p["puuid"] != puuid:
                    g = p.get("riotIdGameName") or p.get("summonerName") or "?"
                    t = p.get("riotIdTagline") or ""
                    conn.execute("INSERT INTO allies VALUES(?,?,?,?)",
                                 (mid, p["puuid"], f"{g}#{t}" if t else g,
                                  p["championName"]))
            conn.commit()
            ajoutes += 1
        known.update(page)
        start += 100
        if len(page) < 100:
            break
    print(f"Historique étendu : +{ajoutes} partie(s). "
          f"Tes matchups personnels sont d'autant plus fiables.")


# ----------------------------------------------------------------------------
# Régénération du dashboard
# ----------------------------------------------------------------------------
def construire_dashboard(conn) -> str:
    """Construit la page dashboard depuis N'IMPORTE quelle base — celle
    du moteur, ou celle d'un autre compte (sélecteur de la fenêtre)."""
    rows = fetch_rows(conn)
    campagne = {"baseline": meta_get(conn, "baseline"),
                "peak": meta_get(conn, "peak"),
                "rush_depart": meta_get(conn, "rush_depart"),
                "jours_abs": meta_get(conn, "abs_par_jour"),
                "compte": meta_get(conn, "riot_id")}
    mot = meta_get(conn, "mot_ia")
    if mot and mot.get("date") != str(date.today()):
        mot = None
    return rendu_html(rows, fetch_deaths(conn), meta_get(conn, "rank"),
                      aggregats(rows), meta_get(conn, "last_sync"),
                      campagne, duos=compagnons(conn, rows), mot=mot)


def regen(conn) -> Path:
    out = BASE / "autopsie.html"
    out.write_text(construire_dashboard(conn), encoding="utf-8")
    return out


# ----------------------------------------------------------------------------
# Fin de session : le coach rend son bilan, systématiquement
# ----------------------------------------------------------------------------
def collecte_session(conn, cfg):
    """Les parties du jour avec les 10 joueurs de chacune — la matière
    première du bilan."""
    key = cfg["api_key"]
    puuid = meta_get(conn, "puuid")
    mids = [r[0] for r in conn.execute(
        "SELECT match_id FROM matches ORDER BY ts DESC LIMIT 14")]
    parties = []
    for mid in mids:
        try:
            m = riot_get(f"https://{ROUTING}.api.riotgames.com/lol/match/"
                         f"v5/matches/{mid}", key)
        except Exception:
            continue
        info = (m or {}).get("info") or {}
        if date.fromtimestamp(
                info.get("gameCreation", 0) / 1000) != date.today():
            continue
        parts = info.get("participants") or []
        moi = next((p for p in parts if p.get("puuid") == puuid), None)
        if not moi:
            continue
        parties.append({
            "heure": time.strftime("%H:%M", time.localtime(
                info.get("gameCreation", 0) / 1000)),
            "crea": info.get("gameCreation", 0),
            "duree": info.get("gameDuration", 0) or 1,
            "win": bool(moi.get("win")),
            "moi": moi,
            "allies": [p for p in parts
                       if p.get("teamId") == moi.get("teamId")],
            "face": [p for p in parts
                     if p.get("teamId") != moi.get("teamId")],
        })
    parties.sort(key=lambda p: p["crea"])
    return parties


def rendu_bilan(parties, cib, pool, rank, rush_dep, cfg=None):
    """Le bilan de session : verdict par partie, bulletin, fautes de
    protocole, mot du coach — et le rapport à coller à Claude. Avec une
    clé Claude dans config.json, le mot devient une analyse rédigée
    complète (on prend le temps qu'il faut)."""
    aujourd = date.today().strftime("%d.%m.%Y")

    def cs_de(p):
        return (p.get("totalMinionsKilled", 0)
                + p.get("neutralMinionsKilled", 0))

    v = sum(1 for g in parties if g["win"])
    p_ = len(parties) - v
    cartes, texte, fautes, forces = [], [], [], []
    pertes_consec, faute_stop = 0, False
    cf = rush_cfg().get("couvre_feu", "20:30")
    for g in parties:
        moi = g["moi"]
        k, d, a = (moi.get("kills", 0), moi.get("deaths", 0),
                   moi.get("assists", 0))
        csm = round(cs_de(moi) / (g["duree"] / 60), 1)
        deg = moi.get("totalDamageDealtToChampions", 0)
        morts_eq = sum(x.get("deaths", 0) for x in g["allies"])
        deg_eq = sum(x.get("totalDamageDealtToChampions", 0)
                     for x in g["allies"]) or 1
        deg_enn = sum(x.get("totalDamageDealtToChampions", 0)
                      for x in g["face"])
        rang_deg = 1 + sum(1 for x in g["allies"]
                           if x.get("totalDamageDealtToChampions", 0) > deg)
        moins_morts = d == min(x.get("deaths", 0) for x in g["allies"])
        pick = moi.get("championName", "?")
        dans_pool = pick in pool["tit"] or pick in pool["situ"]
        effondres = [x for x in g["allies"] if x is not moi
                     and x.get("deaths", 0) >= 10]
        loterie = (not g["win"]) and (
            morts_eq >= 32 or effondres or deg_eq < 0.62 * deg_enn)
        # verdict de la partie
        if g["win"]:
            verd = "Victoire — " + (
                "copie propre, contrat tenu."
                if d <= cib["deaths"] else "gagnée malgré des morts "
                "au-dessus du contrat : à surveiller.")
            cls_v = "ok"
        elif loterie:
            qui = (", ".join(f"{x.get('championName', '?')} "
                             f"{x.get('kills', 0)}/{x.get('deaths', 0)}"
                             for x in effondres[:2])
                   or f"{morts_eq} morts d'équipe")
            verd = (f"Loterie certifiée — alliés effondrés ({qui}). "
                    f"Ta copie dans la tempête : "
                    f"{'top dégâts' if rang_deg == 1 else f'{rang_deg}ᵉ aux dégâts'}"
                    f"{', le moins de morts' if moins_morts else ''}. "
                    f"Rien à sauver côté bot.")
            cls_v = "fog"
        else:
            verd = ("Perdable et perdue — pas d'effondrement allié "
                    "flagrant : celle-là se travaille (replay, choix de "
                    "fights, tempo des récalls).")
            cls_v = "alerte"
        hp = ""
        if not dans_pool:
            hp = (" <span class='chip-hp'>HORS POOL</span>")
            fautes.append(
                f"{g['heure']} — pick {pick}, hors protocole. Si ton "
                f"titulaire était ban : le plan B officiel, c'est "
                f"Vayne ou Tristana. Sinon, c'est une entorse.")
        if pertes_consec >= 2 and not faute_stop:
            faute_stop = True
            fautes.append(
                f"{g['heure']} — partie lancée après 2 défaites de "
                f"suite : le stop-loss dit non, même calme, même sûr "
                f"de toi. Il protège aussi de la file.")
        if g["heure"] >= cf:
            fautes.append(f"{g['heure']} — partie lancée après le "
                          f"couvre-feu ({cf}).")
        pertes_consec = 0 if g["win"] else pertes_consec + 1
        if rang_deg == 1 and len(parties) > 1:
            forces.append(f"top dégâts de ton équipe à {g['heure']}")
        if moins_morts and not g["win"]:
            forces.append(f"le moins de morts de l'équipe à {g['heure']}")

        def lig(x):
            toi = x.get("puuid") == moi.get("puuid")
            st = " style='color:var(--gold);font-weight:600'" if toi else ""
            return (f"<tr{st}><td>{x.get('championName', '?')}"
                    f"{' ←toi' if toi else ''}</td>"
                    f"<td class='mono'>{x.get('kills', 0)}/"
                    f"{x.get('deaths', 0)}/{x.get('assists', 0)}</td>"
                    f"<td class='mono'>{cs_de(x)}</td>"
                    f"<td class='mono'>"
                    f"{x.get('totalDamageDealtToChampions', 0) / 1000:.1f}k"
                    f"</td></tr>")

        res_t = "VICTOIRE" if g["win"] else "DÉFAITE"
        cartes.append(f"""<div class="panneau pg">
<p class="pg-t"><b class="{'t-ok' if g['win'] else 't-ko'}">{res_t}</b>
 · {g['heure']} · {g['duree'] // 60}:{g['duree'] % 60:02d} · {pick}{hp}
 <span class="mono n">{k}/{d}/{a} · {csm} cs/min ·
 {deg / 1000:.1f}k dég</span></p>
<div class="deux-t"><table><tr><th>Ton équipe · {morts_eq} morts</th>
<th>KDA</th><th>CS</th><th>Dég</th></tr>
{''.join(lig(x) for x in g['allies'])}</table>
<table><tr><th>En face</th><th>KDA</th><th>CS</th><th>Dég</th></tr>
{''.join(lig(x) for x in g['face'])}</table></div>
<p class="verd v-{cls_v}">{verd}</p></div>""")
        texte.append(
            f"— {g['heure']} {res_t} {g['duree'] // 60}min · {pick} "
            f"{k}/{d}/{a} · {csm}cs/min · {deg / 1000:.0f}k dég · "
            f"équipe {morts_eq} morts"
            + (" · LOTERIE" if loterie else "")
            + (" · HORS POOL" if not dans_pool else ""))

    # le mot du coach, composé cas par cas
    mots = []
    if not parties:
        mots.append("Aucune partie aujourd'hui — bilan vide, repos "
                    "mérité ou journée off.")
    else:
        if p_ and not v:
            mots.append(f"Session rouge ({v}V·{p_}D). Avant de douter, "
                        f"lis les verdicts : la part de loterie et ta "
                        f"part à toi y sont séparées, chiffres à "
                        f"l'appui.")
        elif v and not p_:
            mots.append(f"Session parfaite ({v}V·{p_}D). Savoure, "
                        f"dors, ne relance pas « une dernière ».")
        else:
            mots.append(f"Session mitigée ({v}V·{p_}D) — normal, c'est "
                        f"le quotidien d'un climb.")
        lot_n = sum(1 for c in cartes if "Loterie certifiée" in c)
        if lot_n:
            mots.append(f"{lot_n} défaite(s) sur {p_} porte(nt) le "
                        f"tampon loterie — alliés effondrés, rien à "
                        f"corriger côté bot.")
        contrats = sum(1 for g in parties
                       if g["moi"].get("deaths", 0) <= cib["deaths"] + 0.6)
        mots.append(f"Contrat morts tenu sur {contrats}/{len(parties)} "
                    f"parties" + (" — la copie individuelle est propre."
                                  if contrats == len(parties) else "."))
        if len(parties) >= 2:
            m_seq = [g["moi"].get("deaths", 0) for g in parties]
            c_seq = [round(cs_de(g["moi"]) / (g["duree"] / 60), 1)
                     for g in parties]
            fil = (f"Le fil de la session : morts "
                   f"{'→'.join(str(x) for x in m_seq)}, CS/min "
                   f"{'→'.join(str(x) for x in c_seq)} — ")
            if c_seq[-1] < c_seq[0] - 0.8:
                fil += ("le farm s'érode au fil des parties : signal de "
                        "fatigue, raison de plus pour des sessions "
                        "courtes.")
            elif max(m_seq) <= cib["deaths"] + 1.5:
                fil += "constance totale, aucune dérive d'une game à l'autre."
            else:
                fil += "pas de dérive nette d'une partie à l'autre."
            mots.append(fil)
        mots.append("Fautes de protocole : " + (f"{len(fautes)} (détail "
                    f"ci-dessous) — c'est là que vivent tes LP perdus "
                    f"évitables." if fautes else "aucune. Chapeau."))
    rd = rush_dep or {}
    if rank and rd.get("abs") is not None:
        cur = abs_lp(rank.get("tier", ""), rank.get("rank", ""),
                     rank.get("leaguePoints", 0))
        if cur is not None:
            dl = cur - rd["abs"]
            mots.append(f"Campagne : {'+' if dl >= 0 else ''}{dl} LP "
                        f"depuis le départ. La prochaine session part "
                        f"de là, de rien d'autre.")
    rapport = (f"RAPPORT DE SESSION — {aujourd} · {v}V·{p_}D\n"
               + "\n".join(texte) + "\nFautes : "
               + ("; ".join(fautes) if fautes else "aucune")
               + "\n(colle ce bloc à Claude pour l'analyse approfondie)")
    f_html = ("".join(f"<p class='fa'>✗ {f}</p>" for f in fautes)
              or "<p class='fo'>✓ Zéro faute de protocole.</p>")
    fo_html = ("".join(f"<p class='fo'>✓ {f}</p>"
                       for f in sorted(set(forces)))
               or "<p class='n'>—</p>")
    # L'analyse rédigée (si clé Claude) — la vraie, sur toute la session
    analyse = None
    if cfg and parties:
        dossier = (rapport
                   + (f"\nRang actuel : "
                      f"{TIERS_FR.get((rank or {}).get('tier', ''), '?')} "
                      f"{DIVS_FR.get((rank or {}).get('rank', ''), '')} "
                      f"{(rank or {}).get('leaguePoints', 0)} LP"
                      if rank else "")
                   + f"\nPool rush : {', '.join(sorted(pool['tit']))}"
                   + f"\nContrats : morts ≤ {fnum(cib['deaths'])}, "
                     f"CS/min ≥ {fnum(cib['cs_min'])}")
        analyse = bilan_ia(cfg, dossier)
    if analyse:
        bloc_mot = ("<div class=\"panneau mot\"><h2>L'analyse du coach"
                    "</h2><p style=\"white-space:pre-line\">" + analyse
                    + "</p></div>"
                    + "<div class=\"panneau mot\"><h2>Les repères "
                    "chiffrés</h2>"
                    + "".join(f"<p>{m}</p>" for m in mots) + "</div>")
    else:
        astuce = ("" if not cfg
                  or (cfg.get("claude_api_key") or "").strip()
                  else "<p class='n'>Astuce : ajoute "
                       "&quot;claude_api_key&quot; dans config.json et "
                       "ce panneau devient une analyse rédigée sur "
                       "mesure — sinon, colle le rapport ci-dessous à "
                       "Claude dans votre conversation.</p>")
        bloc_mot = ("<div class=\"panneau mot\"><h2>Le mot du coach</h2>"
                    + "".join(f"<p>{m}</p>" for m in mots) + astuce
                    + "</div>")
    return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bilan de session — Autopsie</title>
<style>
@import url('https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=Inter:wght@400;600;700&family=JetBrains+Mono:wght@400;600&display=swap');
:root {{ --abyss:{C['abyss']}; --panel:{C['panel']}; --line:{C['line']};
  --bone:{C['bone']}; --fog:{C['fog']}; --gold:{C['gold']};
  --teal:{C['teal']}; --blood:{C['blood']}; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--abyss); color:var(--bone);
  font:14.5px/1.5 Inter, system-ui, sans-serif; padding:18px 20px 50px; }}
main {{ max-width:1100px; margin:0 auto; }}
.topbar {{ display:flex; align-items:center; gap:16px;
  margin-bottom:16px; }}
.brand {{ font:700 15px "Space Grotesk",system-ui,sans-serif;
  letter-spacing:.06em; }} .brand b {{ color:var(--gold); }}
.t-etat {{ color:var(--blood); font:600 11px Inter,sans-serif;
  text-transform:uppercase; letter-spacing:.16em; }}
h1 {{ font:700 30px "Space Grotesk",system-ui,sans-serif;
  margin:0 0 14px; }} h1 b {{ color:var(--gold); }}
h2 {{ font:700 11px Inter,sans-serif; text-transform:uppercase;
  letter-spacing:.18em; color:var(--fog); margin:0 0 10px; }}
.mono {{ font-family:"JetBrains Mono",Consolas,monospace; }}
.n {{ color:var(--fog); font-size:12px; }}
.panneau {{ background:var(--panel); border:1px solid var(--line);
  border-radius:14px; padding:16px 18px; margin-bottom:14px; }}
.deux {{ display:grid; grid-template-columns:1fr 1fr; gap:14px; }}
@media (max-width:900px) {{ .deux {{ grid-template-columns:1fr; }} }}
.mot p {{ margin:7px 0; font-size:15px; line-height:1.55; }}
.fa {{ color:var(--blood); margin:6px 0; font-size:13.5px; }}
.fo {{ color:var(--teal); margin:6px 0; font-size:13.5px; }}
.pg-t {{ margin:0 0 10px; font-size:15px; }}
.t-ok {{ color:var(--teal); }} .t-ko {{ color:var(--blood); }}
.chip-hp {{ font:700 9px "Space Grotesk",sans-serif;
  letter-spacing:.12em; border:1px solid var(--blood);
  color:var(--blood); padding:2px 6px; border-radius:4px; }}
.deux-t {{ display:grid; grid-template-columns:1fr 1fr; gap:12px; }}
@media (max-width:860px) {{ .deux-t {{ grid-template-columns:1fr; }} }}
table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
th {{ text-align:left; color:var(--fog); font-weight:600;
  font-size:10.5px; text-transform:uppercase; letter-spacing:.08em;
  padding:3px 6px; border-bottom:1px solid var(--line); }}
td {{ padding:3px 6px; border-bottom:1px solid
  rgba(43,43,74,.45); }}
.verd {{ margin:10px 0 0; font-size:13.5px; line-height:1.5;
  border-left:3px solid var(--line); padding-left:10px; }}
.v-ok {{ border-color:var(--teal); }}
.v-fog {{ border-color:var(--fog); color:var(--fog); }}
.v-alerte {{ border-color:var(--blood); }}
textarea {{ width:100%; height:130px; background:#101024;
  color:var(--fog); border:1px solid var(--line); border-radius:9px;
  font:12px "JetBrains Mono",monospace; padding:10px; }}
button {{ background:none; border:1px solid var(--teal);
  color:var(--teal); font:600 12px Inter,sans-serif; padding:7px 14px;
  border-radius:8px; cursor:pointer; margin-top:8px; }}
button:hover {{ background:rgba(61,223,168,.1); }}
</style></head><body><main>
<div class="topbar"><span class="brand">AUTOPSIE<b>.</b></span>
<span class="t-etat">● Bilan de session · {aujourd}</span></div>
<h1>{v}V · {p_}D <b>— le bilan du coach</b></h1>
{bloc_mot}
<div class="deux">
<div class="panneau"><h2>Fautes de protocole</h2>{f_html}</div>
<div class="panneau"><h2>Ce que tu as bien fait</h2>{fo_html}</div>
</div>
{''.join(cartes)}
<div class="panneau"><h2>Pour l'avis approfondi de Claude</h2>
<textarea id="rap" readonly>{rapport}</textarea>
<button id="cbtn" type="button" onclick="copier()">Copier le rapport
</button>
<span class="n"> puis colle-le dans votre conversation.</span></div>
<script>
function copier() {{
  var t = document.getElementById("rap");
  var fini = function () {{
    document.getElementById("cbtn").textContent = "Copié ✓";
  }};
  if (navigator.clipboard) {{
    navigator.clipboard.writeText(t.value).then(fini, function () {{
      t.select(); document.execCommand("copy"); fini();
    }});
  }} else {{ t.select(); document.execCommand("copy"); fini(); }}
}}
</script>
</main></body></html>"""


# ----------------------------------------------------------------------------
# L'Autopsie Profonde — étage 1 : comprendre une partie comme un Master
# qui regarde la game d'un Émeraude. Que des faits, prouvés, chiffrés.
# ----------------------------------------------------------------------------
def analyser_profond(cfg, mid, puuid):
    """Dissèque une partie : phases, bascules, enjeux, états de
    puissance, morts positionnées. Rend un dict, ou None."""
    key = cfg["api_key"]
    m = riot_get(f"https://{ROUTING}.api.riotgames.com/lol/match/v5/"
                 f"matches/{mid}", key) or {}
    tl = riot_get(f"https://{ROUTING}.api.riotgames.com/lol/match/v5/"
                  f"matches/{mid}/timeline", key) or {}
    info = m.get("info") or {}
    frames = (tl.get("info") or {}).get("frames") or []
    parts = info.get("participants") or []
    moi = next((p for p in parts if p.get("puuid") == puuid), None)
    if not moi or not frames:
        return None
    pid = moi["participantId"]
    mon_team = moi["teamId"]
    team_de = {p["participantId"]: p["teamId"] for p in parts}
    champs = {p["participantId"]: p.get("championName", "?")
              for p in parts}
    vis = next((p for p in parts
                if p.get("teamId") != mon_team
                and p.get("teamPosition") == moi.get("teamPosition")),
               None)

    def or_eq(fr):
        a = b = 0
        for pidx, pf in (fr.get("participantFrames") or {}).items():
            if team_de.get(int(pidx)) == 100:
                a += pf.get("totalGold", 0)
            else:
                b += pf.get("totalGold", 0)
        return (a, b) if mon_team == 100 else (b, a)

    def niveaux(fr):
        la, lb, na, nb = 0, 0, 0, 0
        for pidx, pf in (fr.get("participantFrames") or {}).items():
            if team_de.get(int(pidx)) == mon_team:
                la += pf.get("level", 0); na += 1
            else:
                lb += pf.get("level", 0); nb += 1
        return (la / max(1, na), lb / max(1, nb))

    evs = [e for fr in frames for e in fr.get("events", [])]
    kills = sorted((e for e in evs if e.get("type") == "CHAMPION_KILL"),
                   key=lambda e: e["timestamp"])
    objs = [e for e in evs
            if e.get("type") in ("ELITE_MONSTER_KILL", "BUILDING_KILL")]
    drakes = sorted(e["timestamp"] for e in evs
                    if e.get("type") == "ELITE_MONSTER_KILL"
                    and e.get("monsterType") == "DRAGON")
    barons = sorted(e["timestamp"] for e in evs
                    if e.get("type") == "ELITE_MONSTER_KILL"
                    and e.get("monsterType") == "BARON_NASHOR")

    def prochain_drake(t):
        nxt = 300000
        for d in drakes:
            if d <= t:
                nxt = d + 300000
        return nxt - t

    def baron_dans(t):
        nxt = 1200000
        for b in barons:
            if b <= t:
                nxt = b + 360000
        return nxt - t

    # clusters de fights (kills espacés de ≤ 25 s)
    fights = []
    for e in kills:
        if fights and e["timestamp"] - fights[-1]["fin"] <= 25000:
            fights[-1]["evs"].append(e)
            fights[-1]["fin"] = e["timestamp"]
        else:
            fights.append({"debut": e["timestamp"],
                           "fin": e["timestamp"], "evs": [e]})
    for f in fights:
        f["n"] = len(f["evs"])
        i0 = min(len(frames) - 1, max(0, f["debut"] // 60000))
        i1 = min(len(frames) - 1, f["fin"] // 60000 + 2)
        a0, b0 = or_eq(frames[i0])
        a1, b1 = or_eq(frames[i1])
        f["swing"] = (a1 - b1) - (a0 - b0)      # >0 : en ta faveur
        f["lv"] = niveaux(frames[i0])
        f["morts_nous"] = sum(1 for e in f["evs"]
                              if team_de.get(e.get("victimId")) == mon_team)
        f["morts_eux"] = f["n"] - f["morts_nous"]
        f["je_meurs"] = any(e.get("victimId") == pid for e in f["evs"])
        f["mes_kills"] = sum(1 for e in f["evs"]
                             if e.get("killerId") == pid)
        f["shut_donne"] = sum(e.get("shutdownBounty", 0) for e in f["evs"]
                              if team_de.get(e.get("victimId")) == mon_team)
        f["mon_shut"] = sum(e.get("shutdownBounty", 0) for e in f["evs"]
                            if e.get("victimId") == pid)
        f["tueur"] = next((champs.get(e.get("killerId"), "?")
                           for e in f["evs"]
                           if e.get("victimId") == pid), None)
        poss = [e.get("position") or {} for e in f["evs"]]
        f["x"] = sum(p.get("x", 0) for p in poss) / f["n"]
        f["y"] = sum(p.get("y", 0) for p in poss) / f["n"]
        suite = [o for o in objs
                 if f["debut"] <= o["timestamp"] <= f["fin"] + 75000]
        if suite:
            noms = []
            for o in suite:
                if o["type"] == "ELITE_MONSTER_KILL":
                    noms.append({"DRAGON": "drake",
                                 "BARON_NASHOR": "Baron",
                                 "RIFTHERALD": "Héraut"}.get(
                                     o.get("monsterType"), "objectif"))
                else:
                    noms.append("tour")
            f["enjeu"], f["vide"] = ("converti : "
                                     + " + ".join(sorted(set(noms)))), False
        else:
            dd, bb = prochain_drake(f["debut"]), baron_dans(f["debut"])
            if dd > 60000 and bb > 60000:
                f["enjeu"] = (f"aucun objectif en jeu (drake dans "
                              f"{max(0, dd) // 60000}:"
                              f"{(max(0, dd) // 1000) % 60:02d})")
                f["vide"] = True
            else:
                f["enjeu"], f["vide"] = "objectif imminent en jeu", False
    bascules = sorted((f for f in fights
                       if f["n"] >= 2 or abs(f["swing"]) >= 500),
                      key=lambda f: f["debut"])

    # le film : or d'équipe à 10 / 20 / fin + lane à 10
    def delta_a(minute):
        i = min(len(frames) - 1, minute)
        a, b = or_eq(frames[i])
        return a - b

    film = {"d10": delta_a(10), "d20": delta_a(20),
            "dfin": delta_a(len(frames) - 1)}
    lane10 = None
    if vis:
        i10 = min(len(frames) - 1, 10)
        pf = frames[i10].get("participantFrames") or {}
        mo, vo = pf.get(str(pid)) or {}, pf.get(str(vis["participantId"])) or {}
        lane10 = {"or": mo.get("totalGold", 0) - vo.get("totalGold", 0),
                  "cs": (mo.get("minionsKilled", 0)
                         + mo.get("jungleMinionsKilled", 0)
                         - vo.get("minionsKilled", 0)
                         - vo.get("jungleMinionsKilled", 0)),
                  "vis": vis.get("championName", "?")}
    mes_morts = [{"t": e["timestamp"], "x": (e.get("position") or {}).get("x", 0),
                  "y": (e.get("position") or {}).get("y", 0),
                  "par": champs.get(e.get("killerId"), "?"),
                  "shut": e.get("shutdownBounty", 0)}
                 for e in kills if e.get("victimId") == pid]
    return {"mid": mid, "win": bool(moi.get("win")),
            "champ": moi.get("championName", "?"),
            "kda": (moi.get("kills", 0), moi.get("deaths", 0),
                    moi.get("assists", 0)),
            "duree": info.get("gameDuration", 0),
            "bascules": bascules, "film": film, "lane10": lane10,
            "morts": mes_morts, "vis": (vis or {}).get("championName")}


def rendu_review(a, cfg=None, clips=None):
    """La page Autopsie Profonde d'une partie : le film, les bascules
    (avec leurs clips vidéo si le Studio les a produits), la carte, et
    la revue rédigée (clé Claude) ou le rapport à coller."""
    clips_par = dict(clips or [])
    mm = lambda t: f"{t // 60000}:{(t // 1000) % 60:02d}"  # noqa: E731
    pk = lambda v: f"{'+' if v >= 0 else ''}{v / 1000:.1f}k"  # noqa: E731
    k_, d_, as_ = a["kda"]
    res = "VICTOIRE" if a["win"] else "DÉFAITE"
    f_ = a["film"]

    fl = []
    if a["lane10"]:
        lo = a["lane10"]
        c_l = C["teal"] if lo["or"] >= 0 else C["blood"]
        fl.append(f"<span style='color:{c_l}'>Lane vs {lo['vis']} : "
                  f"{'+' if lo['or'] >= 0 else ''}{lo['or']} PO, "
                  f"{'+' if lo['cs'] >= 0 else ''}{lo['cs']} cs à 10 min"
                  f"</span>")
    fl.append(f"Or d'équipe — 10 min : <b>{pk(f_['d10'])}</b> · "
              f"20 min : <b>{pk(f_['d20'])}</b> · "
              f"fin : <b>{pk(f_['dfin'])}</b>")
    if f_["d10"] >= 300 and f_["d20"] <= -300:
        fl.append("Lecture : l'avance des 10 premières minutes s'est "
                  "évaporée entre 10 et 20 — c'est là que la partie "
                  "s'est décidée.")
    elif f_["d10"] <= -300 and f_["dfin"] >= 300:
        fl.append("Lecture : partie remontée depuis un début perdant — "
                  "la patience a payé.")
    elif f_["d20"] <= -1500 and not a["win"]:
        fl.append("Lecture : le trou s'est creusé avant 20 minutes et "
                  "n'a jamais été comblé.")

    def ligne_master(f):
        if f["vide"] and f["je_meurs"] and f["swing"] < 0:
            extra = (f" — et ton shutdown de {f['mon_shut']} PO est "
                     f"parti avec" if f["mon_shut"] else "")
            return ("Fight sans enjeu : rien sur la carte à gagner"
                    + extra + ". La ligne Master : on ne meurt jamais "
                    "ici — céder la zone, reset, arriver en premier "
                    "sur le prochain spawn.")
        if not f["vide"] and f["swing"] > 0 and f["mes_kills"]:
            return ("Bascule convertie, kills + objectif — exactement "
                    "le fight qu'il faut prendre.")
        if f["lv"][0] + 0.7 <= f["lv"][1] and f["swing"] < 0:
            return (f"Fight accepté à niveaux perdants "
                    f"({f['lv'][0]:.1f} contre {f['lv'][1]:.1f}). La "
                    f"ligne Master : on n'accepte pas un teamfight en "
                    f"déficit d'XP — on temporise jusqu'au spike.")
        if f["swing"] < 0 and f["shut_donne"] >= 300:
            return (f"{f['shut_donne']} PO de shutdowns offerts dans "
                    f"l'échange — une prime se protège comme un "
                    f"objectif.")
        if f["swing"] < 0:
            return "Échange perdu sans faute structurelle évidente."
        return "Échange gagné, bien joué collectivement."

    cartes, rap = [], []
    for i, f in enumerate(a["bascules"], 1):
        cs_ = C["teal"] if f["swing"] >= 0 else C["blood"]
        moi_l = []
        if f["je_meurs"]:
            moi_l.append("tu y es mort"
                         + (f" (tué par {f['tueur']})" if f["tueur"]
                            else "")
                         + (f", shutdown de {f['mon_shut']} PO donné"
                            if f["mon_shut"] else ""))
        if f["mes_kills"]:
            moi_l.append(f"{f['mes_kills']} kill(s) pour toi")
        enj_c = C["blood"] if f["vide"] else C["fog"]
        cartes.append(
            f"<div class='bsc'><div class='bsc-n'>{i}</div>"
            f"<div class='bsc-c'><p class='bsc-t'><b>{mm(f['debut'])}</b>"
            f" · {f['morts_eux']} contre {f['morts_nous']} · "
            f"<span style='color:{cs_}'>swing {pk(f['swing'])}</span>"
            f" · <span style='color:{enj_c}'>{f['enjeu']}</span></p>"
            + (f"<p class='bsc-m'>{' · '.join(moi_l)}</p>" if moi_l
               else "")
            + f"<p class='bsc-v'>{ligne_master(f)}</p>"
            + (f"<video controls preload='metadata' "
               f"src='/clips/{a['mid']}/{clips_par[i]}'></video>"
               if i in clips_par else "")
            + "</div></div>")
        rap.append(f"- {mm(f['debut'])} {f['morts_eux']}v{f['morts_nous']}"
                   f" swing {pk(f['swing'])} · {f['enjeu']}"
                   + (" · il y meurt" if f["je_meurs"] else "")
                   + (f" · shutdown donné {f['mon_shut']}"
                      if f["mon_shut"] else "")
                   + f" · niveaux {f['lv'][0]:.1f}v{f['lv'][1]:.1f}")

    # minimap
    S = 430
    kk = S / 15000
    TOURS = [(981, 10441), (1512, 6699), (1169, 4287), (5846, 6396),
             (5048, 4812), (3651, 3696), (10504, 1029), (6919, 1483),
             (4281, 1253), (4318, 13875), (7943, 13411), (10481, 13650),
             (8955, 8510), (9767, 10113), (11134, 11207), (13866, 4505),
             (13327, 8226), (13624, 10572)]
    svg = [f"<rect width='{S}' height='{S}' rx='8' fill='#101024'/>",
           f"<line x1='-8' y1='-8' x2='{S + 8}' y2='{S + 8}' "
           f"stroke='#2b2b5c' stroke-width='52' stroke-linecap='round' "
           f"opacity='.85'/>",
           f"<line x1='8' y1='{S - 8}' x2='{S - 8}' y2='8' "
           f"stroke='#33335f' stroke-width='14' stroke-linecap='round' "
           f"opacity='.8'/>"]
    svg += [f"<rect x='{x * kk - 3:.0f}' y='{S - y * kk - 3:.0f}' "
            f"width='6' height='6' fill='{C['fog']}' opacity='.5' "
            f"transform='rotate(45 {x * kk:.0f} {S - y * kk:.0f})'/>"
            for x, y in TOURS]
    for mt in a["morts"]:
        x, y = mt["x"] * kk, S - mt["y"] * kk
        svg.append(f"<text x='{x:.0f}' y='{y:.0f}' fill='{C['blood']}' "
                   f"font-size='15' font-weight='700' "
                   f"text-anchor='middle'>✕</text>")
    for i, f in enumerate(a["bascules"], 1):
        x, y = f["x"] * kk, S - f["y"] * kk
        cc = C["teal"] if f["swing"] >= 0 else C["blood"]
        svg.append(f"<circle cx='{x:.0f}' cy='{y:.0f}' r='12' "
                   f"fill='{C['panel']}' stroke='{cc}' "
                   f"stroke-width='2'/>"
                   f"<text x='{x:.0f}' y='{y + 4:.0f}' fill='{cc}' "
                   f"font-size='12' font-weight='700' "
                   f"text-anchor='middle'>{i}</text>")
    carte = (f"<svg viewBox='0 0 {S} {S}' width='100%' "
             f"style='max-width:460px'>" + "".join(svg) + "</svg>")

    rapport = (f"AUTOPSIE PROFONDE · {a['champ']} {k_}/{d_}/{as_} · "
               f"{res} {a['duree'] // 60}min"
               + (f"\nLane@10 vs {a['lane10']['vis']} : "
                  f"{a['lane10']['or']:+d} PO, {a['lane10']['cs']:+d} cs"
                  if a["lane10"] else "")
               + f"\nOr équipe @10 {pk(f_['d10'])} · @20 "
                 f"{pk(f_['d20'])} · fin {pk(f_['dfin'])}\nBascules :\n"
               + "\n".join(rap)
               + "\nMorts : " + "; ".join(
                   f"{mm(x['t'])} par {x['par']}"
                   + (f" (shutdown {x['shut']})" if x["shut"] else "")
                   for x in a["morts"]))
    revue = bilan_ia(cfg, rapport, PROMPT_AUTOPSIE) if cfg else None
    bloc_revue = (
        ("<div class='panneau mot'><h2>La revue du Master</h2>"
         f"<p style='white-space:pre-line'>{revue}</p></div>") if revue
        else ("<div class='panneau'><h2>Pour la revue rédigée</h2>"
              "<textarea id='rap' readonly>" + rapport + "</textarea>"
              "<button id='cbtn' type='button' onclick=\"copier()\">"
              "Copier l'autopsie</button>"
              "<span class='n'> puis colle-la à Claude — ou ajoute "
              "une clé claude_api_key pour l'avoir ici même.</span>"
              "</div>"))
    hero_img = ("<img class='fond' src='https://ddragon.leagueoflegends"
                f".com/cdn/img/champion/splash/{a['champ']}_0.jpg' "
                "alt='' onerror=\"this.style.visibility='hidden'\">")
    return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Autopsie profonde — {a['champ']}</title>
<style>
@import url('https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=Inter:wght@400;600;700&family=JetBrains+Mono:wght@400;600&display=swap');
:root {{ --abyss:{C['abyss']}; --panel:{C['panel']}; --line:{C['line']};
  --bone:{C['bone']}; --fog:{C['fog']}; --gold:{C['gold']};
  --teal:{C['teal']}; --blood:{C['blood']}; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--abyss); color:var(--bone);
  font:14.5px/1.5 Inter,system-ui,sans-serif; padding:18px 20px 50px; }}
main {{ max-width:1100px; margin:0 auto; }}
.topbar {{ display:flex; align-items:center; gap:16px;
  margin-bottom:14px; }}
.brand {{ font:700 15px "Space Grotesk",system-ui,sans-serif;
  letter-spacing:.06em; }} .brand b {{ color:var(--gold); }}
.t-etat {{ color:var(--gold); font:600 11px Inter,sans-serif;
  text-transform:uppercase; letter-spacing:.16em; }}
.hero {{ position:relative; border-radius:14px; overflow:hidden;
  border:1px solid var(--line); min-height:150px; margin-bottom:16px;
  background:var(--panel); display:flex; align-items:flex-end; }}
.hero img.fond {{ position:absolute; inset:0; width:100%; height:100%;
  object-fit:cover; object-position:center 20%; }}
.hero .voile {{ position:absolute; inset:0; background:
  linear-gradient(90deg, rgba(19,19,34,.94) 18%, rgba(19,19,34,.4) 60%,
  rgba(19,19,34,.2)), linear-gradient(0deg, rgba(19,19,34,.95),
  rgba(19,19,34,0) 60%); }}
.hero-in {{ position:relative; padding:16px 22px; }}
h1 {{ font:700 29px "Space Grotesk",system-ui,sans-serif; margin:0; }}
h1 b.ok {{ color:var(--teal); }} h1 b.ko {{ color:var(--blood); }}
h2 {{ font:700 11px Inter,sans-serif; text-transform:uppercase;
  letter-spacing:.18em; color:var(--fog); margin:0 0 10px; }}
.mono {{ font-family:"JetBrains Mono",Consolas,monospace; }}
.n {{ color:var(--fog); font-size:12px; }}
.panneau {{ background:var(--panel); border:1px solid var(--line);
  border-radius:14px; padding:16px 18px; margin-bottom:14px; }}
.mot p {{ margin:7px 0; font-size:15px; line-height:1.6; }}
.film p {{ margin:6px 0; font-size:14.5px; }}
.deux {{ display:grid; grid-template-columns:1.25fr 1fr; gap:14px; }}
@media (max-width:950px) {{ .deux {{ grid-template-columns:1fr; }} }}
.bsc {{ display:flex; gap:12px; padding:11px 0;
  border-top:1px solid rgba(43,43,74,.5); }}
.bsc:first-of-type {{ border-top:0; }}
.bsc-n {{ flex:none; width:30px; height:30px; border-radius:50%;
  border:2px solid var(--gold); color:var(--gold); display:flex;
  align-items:center; justify-content:center;
  font:700 14px "Space Grotesk",sans-serif; }}
.bsc-t {{ margin:0; font-size:14px; }}
.bsc-m {{ margin:3px 0 0; font-size:13px; color:var(--gold); }}
.bsc-v {{ margin:6px 0 0; font-size:13.5px; line-height:1.55;
  color:var(--bone); border-left:3px solid var(--line);
  padding-left:9px; }}
.bsc video {{ width:100%; border-radius:10px; margin-top:9px;
  border:1px solid var(--line); background:#000; }}
textarea {{ width:100%; height:120px; background:#101024;
  color:var(--fog); border:1px solid var(--line); border-radius:9px;
  font:12px "JetBrains Mono",monospace; padding:10px; }}
button {{ background:none; border:1px solid var(--teal);
  color:var(--teal); font:600 12px Inter,sans-serif; padding:7px 14px;
  border-radius:8px; cursor:pointer; margin-top:8px; }}
</style></head><body><main>
<div class="topbar"><span class="brand">AUTOPSIE<b>.</b></span>
<span class="t-etat">● Autopsie profonde</span></div>
<div class="hero">{hero_img}<div class="voile"></div>
<div class="hero-in"><h1>{a['champ']} <b class="{'ok' if a['win'] else 'ko'}">
· {res}</b></h1>
<p class="n mono">{k_}/{d_}/{as_} · {a['duree'] // 60}:{a['duree'] % 60:02d}
· {len(a['bascules'])} bascule(s) détectée(s)</p></div></div>
{bloc_revue}
<div class="panneau film"><h2>Le film de la partie</h2>
{''.join(f"<p>{x}</p>" for x in fl)}</div>
<div class="deux">
<div class="panneau"><h2>Les bascules</h2>{''.join(cartes)}</div>
<div class="panneau"><h2>La carte — bascules et tes morts</h2>
{carte}
<p class="n">✕ tes morts · ① ② ③ les bascules (vert : en ta faveur)</p>
</div></div>
<script>
function copier() {{
  var t = document.getElementById("rap");
  if (!t) return;
  var ok = function () {{
    document.getElementById("cbtn").textContent = "Copié ✓";
  }};
  if (navigator.clipboard) {{
    navigator.clipboard.writeText(t.value).then(ok, function () {{
      t.select(); document.execCommand("copy"); ok();
    }});
  }} else {{ t.select(); document.execCommand("copy"); ok(); }}
}}
</script>
</main></body></html>"""


# ----------------------------------------------------------------------------
# LE STUDIO (bêta dormante) : clips vidéo des bascules via le client
# replay OFFICIEL (mêmes API que League Director, l'outil de Riot).
# Activation : "studio": true dans config.json. Chaque étape journalise
# — le premier test terrain se fait ensemble, à froid, hors session.
# ----------------------------------------------------------------------------
def studio_actif(cfg):
    return bool(cfg.get("studio"))


def lcu_req(cfg, methode, chemin, corps=None):
    """Appel générique au client LoL (LCU, lockfile)."""
    lf = trouver_lockfile(cfg)
    if not lf:
        raise RuntimeError("client LoL fermé (lockfile introuvable)")
    parts = lf.read_text(encoding="utf-8", errors="ignore").split(":")
    port, pwd = parts[2], parts[3]
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    auth = base64.b64encode(f"riot:{pwd}".encode()).decode()
    data = json.dumps(corps).encode("utf-8") if corps is not None else None
    req = urllib.request.Request(
        f"https://127.0.0.1:{port}{chemin}", data=data, method=methode,
        headers={"Authorization": f"Basic {auth}",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=8, context=ctx) as r:
        brut = r.read().decode("utf-8")
    return json.loads(brut) if brut.strip() else {}


def replay_api(methode, chemin, corps=None):
    """L'API du client replay (port 2999, sans auth)."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    data = json.dumps(corps).encode("utf-8") if corps is not None else None
    req = urllib.request.Request(
        f"https://127.0.0.1:2999{chemin}", data=data, method=methode,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=8, context=ctx) as r:
        brut = r.read().decode("utf-8")
    return json.loads(brut) if brut.strip() else {}


def studio_preparer_config(cfg):
    """Active EnableReplayApi=1 dans game.cfg (une seule fois, avec
    copie de sauvegarde). Rend True si c'est en place."""
    lf = trouver_lockfile(cfg)
    if not lf:
        return False
    gc = lf.parent / "Config" / "game.cfg"
    if not gc.exists():
        return False
    txt = gc.read_text(encoding="utf-8", errors="ignore")
    if "EnableReplayApi=1" in txt:
        return True
    gc.with_suffix(".cfg.autopsie-bak").write_text(txt, encoding="utf-8")
    if "[General]" in txt:
        txt = txt.replace("[General]", "[General]\nEnableReplayApi=1", 1)
    else:
        txt = "[General]\nEnableReplayApi=1\n" + txt
    gc.write_text(txt, encoding="utf-8")
    return True


def studio_clips(cfg, a, dossier):
    """Enregistre un clip par bascule significative (jusqu'à
    studio_clips_max, 8 par défaut). Rend [(n° bascule, fichier)]."""
    mid = a["mid"]
    try:
        gid = int(str(mid).split("_", 1)[1])
    except Exception:
        journal("Studio : identifiant de partie illisible.")
        return []
    if not studio_preparer_config(cfg):
        journal("Studio : game.cfg introuvable — ouvre le client LoL "
                "puis relance l'autopsie.")
        return []
    journal("Studio : Replay API activée dans game.cfg.")
    try:
        lcu_req(cfg, "POST", f"/lol-replays/v1/rofls/{gid}/download", {})
    except Exception as e:
        journal(f"Studio : demande de téléchargement — {e}")
    pret = False
    for _ in range(40):
        try:
            md = lcu_req(cfg, "GET", f"/lol-replays/v1/metadata/{gid}")
            etat = (md or {}).get("state", "")
            if etat == "watch":
                pret = True
                break
            if etat == "incompatible":
                break
        except Exception:
            pass
        time.sleep(3)
    if not pret:
        journal("Studio : replay indisponible (pas encore prêt, ou "
                "patch différent — les replays ne survivent pas aux "
                "patchs).")
        return []
    journal("Studio : replay prêt — je lance le client replay…")
    try:
        lcu_req(cfg, "POST", f"/lol-replays/v1/rofls/{gid}/watch", {})
    except Exception as e:
        journal(f"Studio : lancement du replay refusé ({e}).")
        return []
    ok = False
    for _ in range(60):
        try:
            replay_api("GET", "/replay/playback")
            ok = True
            break
        except Exception:
            time.sleep(3)
    if not ok:
        journal("Studio : l'API replay (port 2999) ne répond pas — "
                "le replay s'est-il bien ouvert à l'écran ?")
        return []
    journal("Studio : client replay sous contrôle — enregistrement…")
    dossier.mkdir(parents=True, exist_ok=True)
    maxi = int(cfg.get("studio_clips_max", 8) or 8)
    cibles = sorted(a["bascules"], key=lambda f: -abs(f["swing"]))[:maxi]
    faits = []
    for i, f in enumerate(a["bascules"], 1):
        if f not in cibles:
            continue
        deb = max(0.0, f["debut"] / 1000 - 12)
        fin = f["fin"] / 1000 + 8
        chemin = dossier / f"bascule-{i}.webm"
        try:
            try:
                replay_api("POST", "/replay/render",
                           {"selectionName": a["champ"],
                            "fogOfWar": True})
            except Exception:
                pass                     # caméra par défaut, pas bloquant
            replay_api("POST", "/replay/playback",
                       {"time": deb, "paused": False, "speed": 1.0})
            time.sleep(1.5)
            replay_api("POST", "/replay/recording",
                       {"startTime": deb, "endTime": fin,
                        "path": str(chemin), "codec": "webm"})
            lim = time.time() + (fin - deb) + 40
            while time.time() < lim:
                try:
                    if not replay_api("GET", "/replay/recording").get(
                            "recording"):
                        break
                except Exception:
                    break
                time.sleep(2)
            if chemin.exists() and chemin.stat().st_size > 10000:
                faits.append((i, chemin.name))
                journal(f"Studio : clip de la bascule {i} enregistré "
                        f"({len(faits)}/{len(cibles)}).")
            else:
                journal(f"Studio : clip {i} absent — on calibrera "
                        f"ensemble au premier test.")
        except Exception as e:
            journal(f"Studio : bascule {i} — {e}")
    return faits


# ----------------------------------------------------------------------------
# Mode coach : pings horaires, stop-loss, assistant champ select
# ----------------------------------------------------------------------------
def coach(cfg, sync_min=5):
    rappel = cfg.setdefault("rappel_heure", "16:25")
    jours = cfg.setdefault("rappel_jours", [0, 1, 2, 3, 4])   # lun-ven
    # On persiste les rappels dans le config DU DISQUE, jamais le cfg en
    # mémoire : celui-ci peut porter un compte basculé (multi-comptes),
    # et l'écrire ferait passer un smurf pour le compte principal.
    try:
        disque = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        disque = dict(cfg)
    disque.setdefault("rappel_heure", rappel)
    disque.setdefault("rappel_jours", jours)
    CONFIG_PATH.write_text(json.dumps(disque, indent=2, ensure_ascii=False),
                           encoding="utf-8")
    rush = rush_cfg()
    champs = charger_champions()
    meta_j = charger_meta()
    tags_j = charger_tags()
    port_ui = serveur_ui(int(cfg.get("port_ui", 27315) or 27315))
    url_ui = f"http://127.0.0.1:{port_ui}/"
    journal(f"Fenêtre de l'appli : {url_ui}")
    if not SRV_UI["ouverte"]:
        res_f = ouvrir_fenetre_app(url_ui)
        if res_f:
            SRV_UI["ouverte"] = True
            if res_f == "app":
                reduire_console()
    conn = db_connect()
    cle_ko = {"v": None}    # dernière clé morte signalée (anti-spam)
    noms_jours = ["lun", "mar", "mer", "jeu", "ven", "sam", "dim"]
    print("— Mode coach actif —")
    print(f"  Rappel de session : {rappel} ({', '.join(noms_jours[j] for j in jours)})")
    print(f"  Stop-loss : 2 défaites de suite · bloc : {SESSION_MAX} parties max")
    if rush.get("actif"):
        try:
            fin_r = date.fromisoformat(rush.get("fin", ""))
        except (TypeError, ValueError):
            fin_r = FIN_DE_SAISON
        print(f"  RUSH actif jusqu'au {fin_r.strftime('%d.%m.%Y')} : "
              f"budget {rush['budget_semaine']}/j semaine, "
              f"{rush['budget_weekend']}/j week-end · "
              f"couvre-feu {rush['couvre_feu']}")
    print(f"  Synchro toutes les {sync_min} min · champ select surveillée "
          f"(client {'détecté' if trouver_lockfile(cfg) else 'fermé pour l’instant'})")
    print("  Ctrl+C pour arrêter.\n")
    tick, en_select, en_game = 0, False, False
    lobby_profils = {}
    pas_sync = max(1, int(sync_min * 60 / 3))
    while True:
        try:
            now = datetime.now()
            # 1 — rappel « c'est l'heure de jouer »
            if (now.strftime("%H:%M") == rappel and now.weekday() in jours
                    and meta_get(conn, "ping_jour") != str(date.today())):
                if rush.get("actif"):
                    toast("Rush — bloc principal (17h)",
                          "Ta meilleure fenêtre historique : 3-4 parties, "
                          "pool strict, stop à 2 défaites de suite.")
                else:
                    toast("C'est ton créneau en or",
                          "16h30-18h : ta meilleure fenêtre historique. "
                          f"{SESSION_MAX} parties max, stop à 2 défaites.")
                meta_set(conn, "ping_jour", str(date.today()))
            # 1 bis — pings du RUSH : blocs du week-end + couvre-feu
            hm = now.strftime("%H:%M")
            if rush.get("actif"):
                for heure, cle, t1, t2 in (
                        ("10:45", "ping_we1", "Rush — premier bloc (11h)",
                         "3-4 parties, pool strict, stop à 2 défaites "
                         "de suite. Les LP du week-end se gagnent frais."),
                        ("17:00", "ping_we2", "Rush — le bloc en or (17h30)",
                         "Ton meilleur créneau. Dernier bloc de la journée, "
                         "puis couvre-feu.")):
                    if (hm == heure and now.weekday() >= 5
                            and meta_get(conn, cle) != str(date.today())):
                        toast(t1, t2)
                        meta_set(conn, cle, str(date.today()))
            if (hm == rush.get("couvre_feu", "20:30")
                    and meta_get(conn, "ping_cf") != str(date.today())):
                toast("Couvre-feu",
                      "Dernière partie puis on ferme : passé cette heure, "
                      "ton winrate historique ne suit plus.")
                meta_set(conn, "ping_cf", str(date.today()))
            # 2 — synchro + stop-loss + quota
            if tick % pas_sync == 0:
                try:
                    cfg_s = dict(cfg)
                    cfg_s["count"] = 6
                    sync(conn, cfg_s, verbose=False)
                    regen(conn)
                    if cle_ko["v"] is not None:
                        cle_ko["v"] = None
                        ERR_SYNC["txt"] = ""
                        journal("Riot répond à nouveau — on reprend "
                                "le direct.")
                        if VUE_UI["nom"] == "reglages":
                            definir_vue("dashboard")
                except ApiKeyError as e_k:
                    # Clé ou pseudo bloqués en cours de route : on NE
                    # s'arrête plus. La page Réglages s'ouvre avec
                    # l'erreur, la boucle réessaie au tick suivant.
                    ERR_SYNC["txt"] = str(e_k)
                    ident = (cfg.get("api_key"), cfg.get("riot_id"),
                             cfg.get("tag_line"))
                    if ident != cle_ko["v"]:
                        cle_ko["v"] = ident
                        journal(str(e_k))
                        toast("Synchro bloquée — ouvre ⚙",
                              str(e_k)[:160])
                        definir_vue("reglages")
                except Exception as e:
                    print(f"   (synchro reportée : {e})")
                rows = fetch_rows(conn)
                auj = [r for r in rows if r["day"] == date.today()]
                # le briefing du jour : premier contact de la journée
                if (rows and rush.get("actif")
                        and meta_get(conn, "brief_jour") != str(date.today())):
                    try:
                        fin_b = date.fromisoformat(rush.get("fin", ""))
                    except (TypeError, ValueError):
                        fin_b = FIN_DE_SAISON
                    jr = max(0, (fin_b - date.today()).days + 1)
                    toast("Ton briefing du jour est prêt",
                          f"J-{jr} sur la campagne. Le détail — bilan d'hier, "
                          f"fenêtres, consignes — est en tête du dashboard.")
                    meta_set(conn, "brief_jour", str(date.today()))
                if (len(auj) >= 2 and not auj[-1]["win"] and not auj[-2]["win"]
                        and meta_get(conn, "stop_mid") != auj[-1]["match_id"]):
                    cuis = (auj[-1]["deaths"] >= 6 and auj[-2]["deaths"] >= 6)
                    toast("Deux défaites de suite" + (" — cuisantes" if cuis else ""),
                          "Le protocole dit stop. Clavier posé, on autopsie "
                          "à froid. Tes LP te remercieront demain.")
                    meta_set(conn, "stop_mid", auj[-1]["match_id"])
                    generer_mot(conn, cfg, "le stop-loss vient de tomber : "
                                "2 défaites de suite")
                budget_j = (rush["budget_weekend"]
                            if date.today().weekday() >= 5
                            else rush["budget_semaine"])
                if (len(auj) >= budget_j
                        and meta_get(conn, "quota_jour") != str(date.today())):
                    toast(f"{len(auj)} parties aujourd'hui — budget atteint",
                          "Peu importe le score : le rush se gagne sur des "
                          "parties fraîches. Clavier posé, à demain.")
                    meta_set(conn, "quota_jour", str(date.today()))
                # la police du rush : pratiques contre-productives, en direct
                for cle, t1, t2 in police_live(conn, rows, pool_auto(rows),
                                               role_principal(rows)):
                    if meta_get(conn, cle) != "ok":
                        toast(t1, t2)
                        meta_set(conn, cle, "ok")
                # le mot du coach IA : à la fin de la session (40 min calmes)
                derniere = rows[-1] if rows else None
                if (derniere and len(auj) >= 2
                        and meta_get(conn, "mot_ia_mid") != derniere["match_id"]
                        and time.time() * 1000 - derniere["ts"]
                        - derniere["duration"] * 1000 > 40 * 60000):
                    generer_mot(conn, cfg, "fin de session détectée "
                                "(40 minutes sans nouvelle partie)")
            # 2 bis — bouton « Fin de session » pressé ?
            if DEMANDES_UI.get("fin_session"):
                DEMANDES_UI["fin_session"] = False
                journal("Fin de session — je prépare le bilan…"
                        + (" (analyse rédigée incluse : on prend le "
                           "temps qu'il faut)"
                           if (cfg.get("claude_api_key") or "").strip()
                           else ""))
                try:
                    sync(conn, dict(cfg, count=10), verbose=False)
                except Exception:
                    pass
                try:
                    parties_s = collecte_session(conn, cfg)
                    rows_b = fetch_rows(conn)
                    cib_b = cibles_pour(
                        role_principal(rows_b),
                        (meta_get(conn, "rank") or {}).get("tier"))
                    (BASE / "bilan.html").write_text(
                        rendu_bilan(parties_s, cib_b, pool_auto(rows_b),
                                    meta_get(conn, "rank"),
                                    meta_get(conn, "rush_depart"),
                                    cfg=cfg),
                        encoding="utf-8")
                    definir_vue("bilan")
                    print("   Bilan prêt — la fenêtre bascule.")
                except Exception as e:
                    print(f"   (bilan impossible : {e})")

            # 2 bis b — bouton « Autopsier » sur une partie ?
            mid_a = DEMANDES_UI.pop("autopsie", None)
            if mid_a:
                journal(f"Autopsie profonde de {mid_a}…")
                try:
                    a_ = analyser_profond(cfg, mid_a,
                                          meta_get(conn, "puuid"))
                    if a_:
                        if (cfg.get("claude_api_key") or "").strip():
                            journal("Revue rédigée en cours — on prend "
                                    "le temps qu'il faut…")
                        (BASE / "review.html").write_text(
                            rendu_review(a_, cfg=cfg), encoding="utf-8")
                        definir_vue("review")
                        journal("Autopsie prête — la fenêtre bascule.")
                        if studio_actif(cfg):
                            def _studio(a2=a_, cfg2=dict(cfg)):
                                try:
                                    fl = studio_clips(
                                        cfg2, a2,
                                        BASE / "clips" / str(a2["mid"]))
                                    if fl:
                                        (BASE / "review.html").write_text(
                                            rendu_review(a2, cfg=cfg2,
                                                         clips=fl),
                                            encoding="utf-8")
                                        journal(f"Studio : {len(fl)} "
                                                f"clip(s) intégrés à la "
                                                f"review.")
                                except Exception as e2:
                                    journal(f"Studio : {e2}")
                            import threading as _th
                            _th.Thread(target=_studio,
                                       daemon=True).start()
                    else:
                        journal("Partie introuvable ou timeline "
                                "indisponible pour cette game.")
                except Exception as e:
                    journal(f"(autopsie impossible : {e})")

            # 2 ter — le compte connecté a-t-il changé ? (multi-comptes)
            if tick % 30 == 0:
                c_lcu = lcu_compte(cfg)
                if c_lcu and activer_compte(cfg, *c_lcu):
                    print(f"   Bascule de compte → {c_lcu[0]}#{c_lcu[1]} "
                          f"(base séparée)")
                    toast(f"Compte détecté : {c_lcu[0]}#{c_lcu[1]}",
                          "Je bascule l'analyse. Base séparée — aucun "
                          "mélange avec ton compte principal. Historique "
                          "complet au prochain lancement.")
                    conn.close()
                    conn = db_connect()
                    try:
                        sync(conn, cfg, verbose=False)
                        regen(conn)
                    except Exception as e:
                        print(f"   (première synchro du compte : {e})")
                    definir_vue("dashboard")
            # 3 — champ select (toutes les 3 s)
            session, _ = lcu_champ_select(cfg)
            if session:
                cell = session.get("localPlayerCellId")
                moi = next((p for p in session.get("myTeam", [])
                            if p.get("cellId") == cell), {})
                cid = moi.get("championId") or moi.get("championPickIntent") or 0
                pick = champs.get(cid)
                ennemis = [champs.get(p.get("championId"))
                           for p in session.get("theirTeam", [])
                           if champs.get(p.get("championId"))]
                b = session.get("bans", {}) or {}
                bans = [champs.get(i) for i in
                        (b.get("myTeamBans", []) + b.get("theirTeamBans", []))
                        if champs.get(i)]
                rows = fetch_rows(conn)
                out = BASE / "conseil.html"
                out.write_text(rendu_conseil(pick, ennemis, bans, rows,
                                             meta=meta_j),
                               encoding="utf-8")
                if not en_select:
                    print("   Champ select détectée — la fenêtre bascule.")
                    definir_vue("conseil")
                    en_select = True
            else:
                if en_select and not en_game:
                    definir_vue("dashboard")
                en_select = False
            # 3 bis — en partie : le compagnon in-game (toutes les ~15 s)
            if tick % 5 == 0:
                lg = live_game()
                if lg:
                    try:
                        rows_g = fetch_rows(conn)
                        rk = meta_get(conn, "rank") or {}
                        cib_g = cibles_pour(
                            role_principal(rows_g) if rows_g else "BOTTOM",
                            rk.get("tier"))
                        outg = BASE / "ingame.html"
                        outg.write_text(
                            rendu_ingame(lg, cib_g, profils=lobby_profils,
                                         rows=rows_g, meta=meta_j,
                                         tags=tags_j),
                            encoding="utf-8")
                        if not en_game:
                            print("   Partie détectée — compagnon in-game.")
                            definir_vue("ingame")
                            en_game = True
                            # le tableau de partie : rangs du lobby (~30 s)
                            noms = [(p.get("riotIdGameName")
                                     or p.get("summonerName") or "",
                                     p.get("riotIdTagLine") or "")
                                    for p in lg.get("allPlayers", []) or []]
                            lobby_profils = profils_lobby(
                                cfg, [nm for nm in noms if nm[0] and nm[1]])
                            outg.write_text(
                                rendu_ingame(lg, cib_g,
                                             profils=lobby_profils,
                                             rows=rows_g, meta=meta_j,
                                             tags=tags_j),
                                encoding="utf-8")
                    except Exception:
                        pass
                else:
                    if en_game:
                        definir_vue("dashboard")
                        tick = -1   # partie finie → synchro immédiate
                    en_game = False
                    lobby_profils = {}
            time.sleep(3)
            tick += 1
        except KeyboardInterrupt:
            print("\nCoach arrêté. À la prochaine session.")
            return


# ----------------------------------------------------------------------------
# Point d'entrée
# ----------------------------------------------------------------------------
def main():
    args = sys.argv[1:]
    demo = "--demo" in args
    ouvrir = "--open" in args
    watch = None
    if "--watch" in args:
        i = args.index("--watch")
        watch = int(args[i + 1]) if i + 1 < len(args) and args[i + 1].isdigit() else 10

    if demo:
        rows, dts, rank, campagne = demo_rows()
        duos_demo = [
            {"nom": "TonPoteDuo#EUW", "n": 9, "wr_avec": 33, "wr_sans": 57},
            {"nom": "LeSmurf#MSTR", "n": 5, "wr_avec": 80, "wr_sans": 50}]
        mot_demo = {"date": str(date.today()), "txt": (
            "Belle journée de protocole : deux victoires sur trois, à 17h, "
            "sur tes titulaires — c'est exactement la version de toi qui "
            "monte. Le point noir est ailleurs : 33 % sur 9 parties avec "
            "TonPoteDuo#EUW, contre 57 % sans lui. Ce n'est plus une "
            "impression, c'est un écart de 24 points — en LP de campagne, "
            "ce duo te coûte ta marge. Garde-le pour la flex cette semaine. "
            "Draven reste ta némésis (17 % sur 6) : ban systématique tant "
            "que le rush dure. Consigne de demain : bloc de 17h, trois "
            "parties, Jinx premier pick, et pas une seule file lancée après "
            "le couvre-feu.")}
        html = rendu_html(rows, dts, rank, aggregats(rows),
                          datetime.now().strftime("%d.%m.%Y %H:%M"),
                          campagne, demo=True, duos=duos_demo, mot=mot_demo)
        out = BASE / "autopsie-demo.html"
        out.write_text(html, encoding="utf-8")
        sel = BASE / "conseil-demo.html"
        sel.write_text(rendu_conseil("Jinx", ["Caitlyn", "Leona"], ["Yasuo"],
                                     rows, demo=True, meta=charger_meta()),
                       encoding="utf-8")
        print(f"Dashboard de démo : {out}")
        print(f"Champ select de démo : {sel}")
        if ouvrir:
            webbrowser.open(out.as_uri())
        return

    cfg = load_config(reset_key="--reset-key" in args)
    # Hygiène du pseudo : « Nom#TAG » collé entier, espaces, # parasites.
    try:
        _rid = str(cfg.get("riot_id") or "").strip()
        _tag = str(cfg.get("tag_line") or "").strip().lstrip("#").strip()
        if "#" in _rid:
            _rid, _reste = _rid.split("#", 1)
            _rid = _rid.strip()
            if _reste.strip():
                _tag = _reste.strip().lstrip("#").strip()
        if _rid:
            cfg["riot_id"] = _rid
        if _tag:
            cfg["tag_line"] = _tag
    except Exception:
        pass
    cfg = entretien(cfg, force="--objectif" in args)
    if "--games" in args:
        i = args.index("--games")
        cfg["count"] = max(1, min(100, int(args[i + 1])))
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False),
                               encoding="utf-8")

    if "--soiree" in args:
        # Rapport de la journée : chaque partie avec les scores des 10
        # joueurs — à copier-coller à ton coach pour l'autopsie.
        conn = db_connect()
        key = cfg["api_key"]
        puuid = meta_get(conn, "puuid")
        aujourd = date.today()
        mids = [r[0] for r in conn.execute(
            "SELECT match_id FROM matches ORDER BY ts DESC LIMIT 12")]
        lignes_j = []
        for mid in mids:
            try:
                m = riot_get(f"https://{ROUTING}.api.riotgames.com/lol/"
                             f"match/v5/matches/{mid}", key)
            except Exception:
                continue
            info = (m or {}).get("info") or {}
            if date.fromtimestamp(
                    info.get("gameCreation", 0) / 1000) != aujourd:
                continue
            duree = info.get("gameDuration", 0)
            parts = info.get("participants") or []
            moi = next((p for p in parts if p.get("puuid") == puuid), None)
            if not moi:
                continue
            res = "VICTOIRE" if moi.get("win") else "DÉFAITE"
            heure = time.strftime(
                "%H:%M", time.localtime(info.get("gameCreation", 0) / 1000))

            def lj(p):
                cs = (p.get("totalMinionsKilled", 0)
                      + p.get("neutralMinionsKilled", 0))
                deg = p.get("totalDamageDealtToChampions", 0)
                etoile = " ←toi" if p.get("puuid") == puuid else ""
                return (f"{p.get('championName', '?'):<12} "
                        f"{p.get('kills', 0)}/{p.get('deaths', 0)}/"
                        f"{p.get('assists', 0):<3} {cs:>3}cs "
                        f"{deg / 1000:.1f}k dég{etoile}")

            allies = [p for p in parts
                      if p.get("teamId") == moi.get("teamId")]
            face = [p for p in parts
                    if p.get("teamId") != moi.get("teamId")]
            m_all = sum(p.get("deaths", 0) for p in allies)
            lignes_j.append(
                f"\n━━ {heure} · {res} · {duree // 60}:{duree % 60:02d} · "
                f"morts de ton équipe : {m_all}\n   TON ÉQUIPE\n"
                + "".join(f"     {lj(p)}\n" for p in allies)
                + "   EN FACE\n"
                + "".join(f"     {lj(p)}\n" for p in face))
        if not lignes_j:
            print("Aucune partie aujourd'hui dans la base — lance d'abord "
                  "l'appli pour synchroniser, puis reviens.")
        else:
            rapport = (f"RAPPORT DE SOIRÉE — {aujourd.strftime('%d.%m.%Y')}"
                       + "".join(lignes_j)
                       + "\n(copie-colle tout ce bloc à ton coach)")
            print(rapport)
            (BASE / "rapport-soiree.txt").write_text(rapport,
                                                     encoding="utf-8")
            print(f"\nAussi écrit dans : {BASE / 'rapport-soiree.txt'}")
        conn.close()
        return

    if "--dossier" in args:
        conn = db_connect()
        try:
            sync(conn, cfg)
        except ApiKeyError as e:
            print(f"\n[!] {e}")
            conn.close()
            sys.exit(1)
        rows = fetch_rows(conn)
        if not rows:
            print("Pas encore de parties en base — joue ou lance --deep.")
            conn.close()
            return
        agg = aggregats(rows)
        rank = meta_get(conn, "rank")
        campagne = {"baseline": meta_get(conn, "baseline"),
                    "peak": meta_get(conn, "peak"),
                    "rush_depart": meta_get(conn, "rush_depart"),
                    "jours_abs": meta_get(conn, "abs_par_jour")}
        pool = pool_auto(rows)
        cib = cibles_pour(agg["role"], (rank or {}).get("tier"))
        out = BASE / "dossier-coach.md"
        out.write_text(dossier_coach(conn, rows, agg, rank, campagne,
                                     pool, cib), encoding="utf-8")
        conn.close()
        print(f"\nDossier écrit : {out}")
        print("Colle son contenu à Claude (claude.ai) : tu auras le mot du "
              "coach,\nrédigé pour TA session — pas une phrase bateau. "
              "Ou mets une clé API\nAnthropic dans config.json "
              "(\"claude_api_key\") pour l'automatique.")
        return

    if "--coach" in args:
        i = args.index("--coach")
        mins = int(args[i + 1]) if i + 1 < len(args) and args[i + 1].isdigit() else 5
        # La fenêtre s'ouvre TOUT DE SUITE, sur le journal de démarrage —
        # tout se passe dans l'appli ; la console n'est que le moteur.
        CFG_LIVE["ref"] = cfg
        port_ui0 = serveur_ui(int(cfg.get("port_ui", 27315) or 27315))
        definir_vue("demarrage")
        res_f = ouvrir_fenetre_app(f"http://127.0.0.1:{port_ui0}/")
        if res_f:
            SRV_UI["ouverte"] = True
            if res_f == "app":
                reduire_console()
        journal(f"Cerveau Autopsie v{__version__}")
        journal("Vérification du compte et de la clé…")
        reparer_identite(cfg)
        compte_lcu = lcu_compte(cfg)
        if compte_lcu and activer_compte(cfg, *compte_lcu):
            journal(f"Compte connecté dans le client : "
                    f"{compte_lcu[0]}#{compte_lcu[1]} — j'analyse "
                    f"celui-là (base séparée, aucun mélange).")
        conn0 = db_connect()
        try:
            premiere = conn0.execute(
                "SELECT COUNT(*) FROM matches").fetchone()[0] == 0
            cle_bloquee = {"v": False}
            try:
                sync(conn0, cfg)
            except ApiKeyError as e:
                # Clé morte ou abîmée → tout se passe DANS la fenêtre :
                # la page Réglages s'affiche, j'attends la nouvelle clé,
                # puis je reprends tout seul. Plus jamais de deuxième
                # fenêtre, jamais de crash.
                print(f"\n[!] {e}")
                ERR_SYNC["txt"] = str(e)
                journal(str(e))
                journal("Corrige le champ en cause dans la page Réglages "
                        "ci-contre, Enregistre — je reprends tout seul.")
                toast("Synchro bloquée — ouvre ⚙", str(e)[:160])
                definir_vue("reglages")
                avant = (cfg.get("api_key"), cfg.get("riot_id"),
                         cfg.get("tag_line"))
                for _ in range(600):              # jusqu'à 10 minutes
                    time.sleep(1)
                    if (cfg.get("api_key"), cfg.get("riot_id"),
                            cfg.get("tag_line")) != avant:
                        journal("Réglages reçus — je relance la "
                                "synchronisation.")
                        break
                try:
                    sync(conn0, cfg)
                except Exception as e2:
                    cle_bloquee["v"] = True
                    print(f"    (toujours bloqué : {e2} — l'appli tourne "
                          f"quand même, la clé se change à tout moment "
                          f"via ⚙ Réglages)")
            except RuntimeError as e:
                # Jamais bloquer le démarrage : on explique, on continue,
                # la boucle du coach réessaiera.
                print(f"\n[!] Synchro refusée : {e}")
            except (urllib.error.HTTPError, urllib.error.URLError) as e:
                print(f"\n[!] Synchro impossible pour l'instant : {e} — "
                      f"l'appli démarre quand même et réessaiera.")
            n_base = conn0.execute(
                "SELECT COUNT(*) FROM matches").fetchone()[0]
            if premiere or (n_base < 150
                            and not meta_get(conn0, "backfill_ok")):
                journal(("Première installation — je remonte ton "
                         "historique tout seul" if premiere else
                         f"Base incomplète ({n_base} parties) — je finis "
                         f"de remonter ton historique")
                        + " (~250 parties, quelques minutes, une seule "
                          "fois)…")
                try:
                    deep_sync(conn0, cfg, 250)
                    meta_set(conn0, "backfill_ok", 1)
                    journal("Historique complet.")
                except Exception as e:
                    journal(f"Historique partiel ({e}) — je reprendrai "
                            f"au prochain lancement.")
            journal("Synchronisation terminée — je construis le "
                    "dashboard…")
            if not cle_bloquee["v"]:
                ERR_SYNC["txt"] = ""
            regen(conn0)
            obj_neuf = False
            if not cle_bloquee["v"]:
                # LA première question : tant que le joueur n'a pas dit
                # son objectif (et qu'aucun palier n'est fixé), la
                # fenêtre le lui demande avant tout le reste.
                r_now = {**RUSH_DEFAUT, **(cfg.get("rush") or {})}
                if (not (cfg.get("objectif_reel") or "").strip()
                        and (r_now.get("objectif") or "").upper()
                        not in TIERS):
                    journal("Avant tout : ton objectif. Réponds dans "
                            "la page ci-contre, tout se construit "
                            "autour.")
                    definir_vue("objectif")
                    for _ in range(600):          # jusqu'à 10 minutes
                        time.sleep(1)
                        if (cfg.get("objectif_reel") or "").strip():
                            obj_neuf = True
                            break
            if cle_bloquee["v"]:
                definir_vue("reglages")
            elif (premiere or obj_neuf
                    or not (BASE / "dossier.html").exists()):
                # Le dossier d'arrivée : SON compte lu, SON programme
                # calculé — et à la première installation, c'est la
                # première chose qu'on voit, avant le dashboard.
                journal("Je rédige le dossier du joueur — profil, "
                        "chantiers, horaires, programme…")
                try:
                    construire_dossier(conn0, cfg)
                except Exception as e_:
                    print(f"   (dossier reporté : {e_})")
                definir_vue("dossier" if (premiere or obj_neuf)
                            else "dashboard")
            else:
                definir_vue("dashboard")
        except ApiKeyError as e:
            print(f"\n[!] {e}")
            sys.exit(1)
        finally:
            conn0.close()
        coach(cfg, mins)
        return

    if "--deep" in args:
        i = args.index("--deep")
        total = int(args[i + 1]) if i + 1 < len(args) and args[i + 1].isdigit() else 300
        conn = db_connect()
        try:
            sync(conn, cfg)          # s'assure que le puuid et le rang sont là
            deep_sync(conn, cfg, total)
        except ApiKeyError as e:
            print(f"\n[!] {e}")
            conn.close()
            sys.exit(1)
        out = regen(conn)
        conn.close()
        print(f"Dashboard à jour : {out}")
        if ouvrir:
            webbrowser.open(out.as_uri())
        return

    while True:
        conn = db_connect()
        try:
            sync(conn, cfg)
        except ApiKeyError as e:
            print(f"\n[!] {e}")
            conn.close()
            sys.exit(1)
        out = regen(conn)
        rows = fetch_rows(conn)
        if rows:
            agg = aggregats(rows)
            cib = cibles_pour(agg["role"],
                              (meta_get(conn, "rank") or {}).get("tier"))
            print("\n— Le verdict du coach —")
            for _, cls, titre, texte in verdict_coach(
                    rows, agg, pool_auto(rows), cib, meta_get(conn, "rank"),
                    compagnons(conn, rows))[:3]:
                print(f"  [{'+' if cls == 'bon' else '!' if cls == 'mauvais' else 'i'}] "
                      f"{titre} — {texte}")
        conn.close()
        print(f"\nDashboard à jour : {out}")
        if ouvrir:
            webbrowser.open(out.as_uri())
            ouvrir = False
        if not watch:
            break
        print(f"— mode veille : prochaine synchro dans {watch} min (Ctrl+C pour arrêter)")
        try:
            time.sleep(watch * 60)
        except KeyboardInterrupt:
            print("\nArrêt du mode veille.")
            break


if __name__ == "__main__":
    main()
