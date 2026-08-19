# AUTOPSIE — Architecture V0 (contrat de modules)

Ce document est le **contrat impératif** entre modules. Le GDD (`docs/GDD-v1.md`)
dit *quoi* ; ce fichier dit *comment*. Toute signature listée ici doit exister
telle quelle. Périmètre V0 : M1 (ingestion) + M5 (règles) + M6 (cartographie)
+ pipeline + CLI + rapport + API locale minimale. M3/M4/M7 = stubs documentés.

## Arborescence et propriété des fichiers

```
autopsie/
  config.py        FONDATION (ne pas modifier) — Settings, Thresholds
  constants.py     FONDATION — carte, tours, objectifs, timers, tags
  models.py        FONDATION — dataclasses partagées
  db.py            FONDATION — SQLite (schéma + accès)
  ingest/          M1  — normalize.py (pur), riot.py (IO réseau)
  rules/           M5  — geometry.py, spawns.py, engine.py, context.py
  mapping/         M6  — render.py (Pillow), assets.py (fond de carte)
  pipeline.py      ORCHESTRATION — DTO → base → tags → images
  report.py        RAPPORTS — dossier d'autopsie MD par partie + rapport global
  cli.py           CLI — argparse, entrée `autopsie`
  api/server.py    API locale FastAPI (lecture + validation)
  sync/            M3 stub (V1) ; clip/  M4 stub (V1) ; verdict/  M7 stub (V1.5)
tests/
  factories.py     FONDATION — DTO synthétiques + demo_game()
  test_*.py        un fichier par module, colocalisé avec son constructeur
```

Chaque module écrit **uniquement** ses fichiers assignés et ses tests.

## Flux de données

```
Riot API (ou fichiers JSON) ──ingest.normalize──▶ modèles ──db──▶ SQLite
SQLite ──rules.context.build_context──▶ RuleContext ──rules.engine──▶ tags (db)
SQLite ──mapping.render──▶ PNG (morts par partie, heatmap cumulée)
SQLite ──report──▶ out/<match_id>/autopsie.md + out/rapport-global.md
```

`pipeline.process_match(conn, settings, match_dto, timeline_dto)` orchestre
tout ; il est appelable hors-ligne avec des DTO venus de fichiers (tests, démo).

## Conventions transversales

- **Frame la plus proche** d'un instant t (ms) : `minute = (t + 30000) // 60000`
  (bornée à la dernière frame). Les frames réelles ont un léger jitter :
  la minute d'une frame = `round(frame["timestamp"] / 60000)`. La timeline
  réelle se termine par une frame PARTIELLE hors grille : si deux frames
  arrondissent à la même minute, la plus récente gagne (dédoublonnage dans
  `extract_player_frames`).
- **Distances** : euclidiennes, en unités de jeu (carte [0, 15000]²).
- `gameDuration` : en secondes si < 100000, sinon en millisecondes (vieux matchs).
- Position des wards : la timeline n'en fournit PAS → approximée par la
  position du **poseur** à la frame la plus proche du WARD_PLACED (limitation
  documentée, GDD §6 R2).
- Aucune requête réseau dans les tests ; `riotwatcher` importé paresseusement
  (dans les fonctions), jamais au niveau module.

## M1 — `autopsie/ingest/`

`normalize.py` (fonctions PURES, DTO dict → modèles) :

```python
def normalize_match(match_dto: dict, puuid: str) -> MatchSummary
def extract_player_frames(timeline_dto: dict, match_dto: dict, puuid: str) -> list[PlayerFrame]
def extract_kill_events(timeline_dto: dict, match_dto: dict) -> list[KillEvent]
def extract_objective_events(timeline_dto: dict, match_dto: dict) -> list[ObjectiveEvent]
def extract_ward_events(timeline_dto: dict, match_dto: dict) -> list[WardEvent]   # x/y approchés poseur
def extract_building_events(timeline_dto: dict, match_dto: dict) -> list[BuildingEvent]
def extract_deaths(timeline_dto: dict, match_dto: dict, puuid: str) -> list[Death]
```

Détails imposés :
- `participant_id` du joueur : via `info.participants[].puuid == puuid`.
- `cs = totalMinionsKilled + neutralMinionsKilled` ; `cs_min = cs / (duration_s/60)`.
- `kp = (kills + assists) / max(1, kills_équipe)` (somme des kills des 5 coéquipiers).
- `dmg_share = dégâts_champions_joueur / max(1, somme_dégâts_équipe)`.
- `patch` : deux premiers segments de `gameVersion` (ex. "16.16").
- `frames_perso.team_gold_diff` : Σ totalGold équipe − Σ totalGold adverse (frame).
- `Death.dist_closest_ally` : distance position de la MORT (événement, exacte)
  → positions des 4 alliés à la frame la plus proche ; `closest_ally_champion` idem.
- `Death.gold_diff_at_minute` : `team_gold_diff` de la frame la plus proche,
  signe positif = équipe du joueur devant.
- `Death.damage_summary` : depuis `victimDamageReceived` s'il existe :
  `{"total": int, "physical": int, "magic": int, "true": int,
    "par_source": [{"name": str, "total": int}, ...]}` (sources triées desc.).
- `Death.n_killers = 1 + len(assistingParticipantIds)` (killerId 0 = exécution
  → n_killers = len(assists), killer_champion = None).
- `KillEvent.killer_team` : équipe du killerId, None si 0.
- `WardEvent.team_id` : équipe du creatorId (PLACED) / killerId (KILL → "KILLED").
- `BuildingEvent.team_id` = `teamId` du DTO (équipe PROPRIÉTAIRE détruite).

`riot.py` — wrapper IO fin (non testé unitairement au-delà de l'instanciation) :

```python
class RiotIngestor:
    def __init__(self, settings: Settings): ...
    def resolve_puuid(self) -> str                       # account-v1 by-riot-id
    def fetch_match_ids(self, count: int = 50) -> list[str]
        # filtré queue_id + start_time=settings.since_epoch_s (début du suivi)
    def fetch_match(self, match_id: str) -> tuple[dict, dict]  # (match, timeline)
```

## M5 — `autopsie/rules/`

`geometry.py` — géométrie heuristique de la carte (constantes dans
`constants.py`). Zones par PRIORITÉ décroissante : base > rivière > lane > jungle.

```python
def dist(a: tuple[float, float], b: tuple[float, float]) -> float
def zone_of(x: float, y: float) -> str    # "BASE" | "RIVER" | "TOP" | "MID" | "BOT" | "JUNGLE"
def is_enemy_territory(x, y, team) -> bool   # bleu : x+y > 15800 ; rouge : x+y < 13800
def is_enemy_jungle(x, y, team) -> bool      # zone JUNGLE ∧ territoire ennemi
def is_deep_enemy_lane(x, y, team, margin) -> bool
def standing_towers(team, building_events, ts_ms) -> list[tuple[str, int, int, int]]
def dist_nearest_own_tower(x, y, team, building_events, ts_ms) -> float
```

Zones : BASE = à moins de `BASE_RADIUS` de (0,0) ou (15000,15000) ;
RIVER = `|x + y − RIVER_CENTER| ≤ RIVER_HALF_WIDTH` ;
TOP = `x < LANE_EDGE_WIDTH ou y > LANE_EDGE_FAR` ; BOT = `y < LANE_EDGE_WIDTH
ou x > LANE_EDGE_FAR` ; MID = `|x − y| < MID_LANE_HALF_WIDTH` ; sinon JUNGLE.

`is_deep_enemy_lane` : zone ∈ {TOP, MID, BOT} ∧ territoire ennemi ∧
`dist((x,y), nexus_ennemi) ≤ dist(T2_ennemie_de_cette_lane, nexus_ennemi) + margin`.
Les tours détruites (`building_events` avant ts) ne comptent plus comme debout,
mais la ZONE "profonde" reste géométrique (indépendante de l'état des tours).

`spawns.py` — calendrier des spawns dérivé des ELITE_MONSTER_KILL :

```python
def derive_spawns(objective_events: list[ObjectiveEvent], duration_s: int) -> list[tuple[int, str]]
    # [(ts_ms, "DRAGON"|"RIFTHERALD"|"BARON_NASHOR"), ...] trié
def spawns_in_window(spawns, start_ms: int, end_ms: int) -> list[tuple[int, str]]
```

Dérivation : DRAGON premier spawn à `DRAGON_FIRST_SPAWN_S`, puis chaque kill
DRAGON à t → spawn à t + `DRAGON_RESPAWN_S` (si < durée). BARON : premier à
`BARON_FIRST_SPAWN_S`, re-spawn kill + `BARON_RESPAWN_S`. HÉRAUT :
`HERALD_SPAWN_TIMES_S` fixes. (Constantes patch-dépendantes, assumé.)

`context.py` :

```python
@dataclass
class RuleContext:
    match: MatchSummary
    spawns: list[tuple[int, str]]
    kill_events: list[KillEvent]
    ward_events: list[WardEvent]
    building_events: list[BuildingEvent]

def build_context(conn, match: MatchSummary) -> RuleContext   # lit db.*_for()
```

`engine.py` :

```python
def tag_death(death: Death, ctx: RuleContext, th: Thresholds) -> list[TagProposal]
def tag_all_deaths(conn, match: MatchSummary, th: Thresholds) -> int  # écrit en base, → nb morts taggées
```

Règles (GDD §6) — chaque règle indépendante, tags triés par confiance desc. :
- **R1** « Fight sans enjeu » (conf. 0.7) : `dist_closest_ally > th.r1_ally_distance`
  ∧ aucun spawn dans `[t, t + 60 s]` ∧ aucun kill ALLIÉ (killer_team = équipe
  joueur, victime ≠ joueur) dans `[t − 10 s, t + 10 s]`.
- **R2** « Facecheck / vision » (0.75) : `is_enemy_jungle(mort)` ∧ aucun
  WARD_PLACED allié (team_id = équipe joueur) avec position approchée à
  `< th.r2_ward_distance` dans `[t − 90 s, t]`. Ward sans position → ignoré.
- **R3** « Position pré-objectif » (0.7) : ∃ spawn s ∈ `[t, t + 45 s]` ∧
  `dist(mort, fosse(s)) > th.r3_objective_distance` (fosses : `OBJECTIVE_PITS`).
- **R4** « Dive / gank subi » (0.8) : `dist_nearest_own_tower(mort) <
  th.r4_tower_distance` (tours DEBOUT à t) ∧ `n_killers ≥ th.r4_min_killers`.
- **R5** « Une vague de trop » (0.5 max — plafonnée, GDD) :
  `is_deep_enemy_lane(mort)` ∧ `dist_closest_ally > th.r5_ally_distance` ∧
  aucun spawn dans `[t, t + 60 s]`.
- `details` : justification chiffrée courte (ex. "allié le + proche à 4410 u").

Sur `demo_game()` (voir `tests/factories.py`), la vérité terrain attendue est
`DEMO_EXPECTED_TAGS` : le TAG DE TÊTE de chaque mort doit correspondre
exactement (mort 6 → aucun tag). C'est un test obligatoire.

## M6 — `autopsie/mapping/`

`render.py` (Pillow uniquement, pas de numpy) :

```python
def game_to_px(x: float, y: float, size: int) -> tuple[int, int]   # inverse l'axe Y
def load_background(assets_dir: Path, size: int = 512) -> Image    # PNG sinon schéma
def render_match_map(deaths: list[Death], assets_dir, size=512) -> Image
    # marqueurs numérotés par mort + libellé minute
def render_death_map(death: Death, assets_dir, size=512) -> Image  # zoom léger optionnel, simple OK
def render_heatmap(points: list[tuple[int, int]], assets_dir, size=512) -> Image
    # accumulation gaussienne (cercles + GaussianBlur) → LUT chaude → composite
```

Fond schématique si `assets/map11.png` absent : fond sombre, bandes rivière et
trois lanes esquissées, losanges de bases — lisible sans asset externe.

`assets.py` :

```python
def fetch_map_background(assets_dir: Path, version: str = "latest") -> Path
    # télécharge map11.png depuis Data Dragon (ddragon.leagueoflegends.com), jamais appelé par les tests
```

## Pipeline, rapport, CLI — `pipeline.py`, `report.py`, `cli.py`

```python
# pipeline.py
def process_match(conn, settings, match_dto: dict, timeline_dto: dict,
                  puuid: str | None = None) -> MatchSummary
    # normalize → db (idempotent) → tag_all_deaths → images out/<match_id>/
    # puuid explicite prioritaire (fiable après un rename) ; sinon Riot ID
    # de la config, comparé sans casse.
def render_match_images(conn, settings, match_id: str) -> Path
def refresh_tags(conn, settings) -> int   # re-taggue TOUTES les parties (recalibrage)

# dashboard.py
def build_dashboard(conn, settings) -> Path   # out/dashboard.html autonome :
    # tuiles KPI vs cibles, barres morts/partie + ligne de cible, distribution
    # des tags, heatmap et cartes embarquées en base64, tableau des morts par
    # partie. SVG une teinte par série, thème clair/sombre (prefers-color-scheme).

# report.py
def build_match_report(conn, settings, match_id: str) -> Path   # out/<id>/autopsie.md
    # régénère carte.png / mort_N.png si absents (jamais de lien mort)
def build_global_report(conn, settings) -> Path                 # out/rapport-global.md + heatmap.png
```

Rapport de partie : en-tête (champion, résultat, KDA, CS/min vs 7,3, KP vs 55 %,
part de dégâts, vision) puis une **fiche par mort** : minute, zone (geometry),
tueur + assists, dégâts reçus par source, or d'équipe, allié le plus proche,
tags proposés avec confiance et détail, tag validé s'il existe, carte de la
partie référencée. Rapport global : tableau KPI vs cibles (constants TARGET_*),
distribution des tags (pattern dominant en évidence), tendance morts/partie,
heatmap cumulée.

CLI (`argparse`, sous-commandes) :

```
autopsie init                          # crée la base + config.toml depuis l'exemple
autopsie ingest [--count 50]           # via API Riot (RIOT_API_KEY requis)
autopsie ingest --from-files M.json T.json   # hors-ligne (démo/tests)
autopsie demo                          # ingère demo_game() → rapport complet (offline)
autopsie report [MATCH_ID | --all]     # (re)génère les rapports
autopsie dashboard                     # tableau de bord HTML autonome
autopsie heatmap [--last N]            # PNG heatmap cumulée
autopsie validate MATCH_ID             # boucle interactive : tag par mort (1 touche)
autopsie refresh-tags                  # re-applique les règles (après calibrage)
autopsie serve [--port 8877]           # API locale FastAPI
```

`validate` : pour chaque mort, affiche contexte + tags proposés numérotés,
saisie = numéro / `v` (valider tag de tête) / `m` (Misplay mécanique) /
autre numéro de `ALL_TAGS` / `s` (passer) — écrit via `db.validate_death`.

## API locale — `autopsie/api/server.py`

```python
def create_app(db_path: Path | str, settings: Settings | None = None) -> FastAPI
```

Endpoints JSON (pour le front React « Le Test des 30 » en V1) :
`GET /api/matches` · `GET /api/matches/{id}` (match + morts) ·
`GET /api/deaths` · `POST /api/deaths/{id}/validate` body `{"tag": str,
"note": str|null}` · `GET /api/stats` (kpi_summary + tag_counts + cibles) ·
`GET /api/images/heatmap` (PNG streamé, génération à la volée).
Erreurs : 404 si id inconnu, 422 si tag hors `ALL_TAGS`.

## Stubs V1 (petits, documentés, sans logique)

- `sync/__init__.py` : `class OffsetCalibrator` — docstring de l'algo (ROI
  horloge, template matching, offset médian sur ~10 frames) + `NotImplementedError`.
- `clip/__init__.py` : `build_ffmpeg_args(vod_path, offset_s, death_ts_ms,
  before_s=20, after_s=5, *, out_path) -> list[str]` (pur, TESTÉ ;
  `out_path` keyword-only — il suit des paramètres avec défauts) +
  `cut_clip(...)` qui appelle ffmpeg via subprocess (non testé).
- `verdict/__init__.py` : `VERDICT_PROMPT_TEMPLATE` (fr) + `class VerdictClient`
  stub `NotImplementedError` (API Claude, V1.5).

## Tests

- Chaque module : tests unitaires sur fonctions pures via `tests/factories.py`.
- Test d'intégration obligatoire (`tests/test_e2e.py`, phase intégration) :
  `demo_game()` → `process_match` → base peuplée (1 match, 6 morts, frames,
  événements) → tags de tête == `DEMO_EXPECTED_TAGS` → rapports générés →
  API testée via `httpx`/`TestClient` (validation incluse → table corrections).
- `python -m pytest -q` doit passer sans réseau ni clé API.
