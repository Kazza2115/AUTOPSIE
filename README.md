# AUTOPSIE

> Outil de review total semi-automatique pour ADC solo queue.
> **API-first, vidéo-seconde** : l'API Riot sait déjà *tout ce qui s'est passé* ;
> la vidéo ne sert qu'à montrer *à quoi ça ressemblait*.

Après chaque partie classée, AUTOPSIE produit un **dossier d'autopsie** :
chaque mort replacée sur la carte, enrichie de son contexte chiffré (or,
position des alliés, objectifs, dégâts reçus) et pré-taggée avec sa cause
probable. Sur 15-30 parties, l'outil révèle le pattern d'erreur dominant et
mesure la progression vers les cibles (≤ 5 morts, ≥ 7,3 CS/min, ≥ 55 % KP).

Le document de référence est le GDD : [`docs/GDD-v1.md`](docs/GDD-v1.md).
Le contrat technique des modules : [`ARCHITECTURE.md`](ARCHITECTURE.md).

## État d'avancement (roadmap GDD §10)

| Version | Contenu | État |
|---|---|---|
| **V0 — la preuve** | M1 ingestion Riot + M6 heatmap/cartes + fiches de contexte | ✅ implémenté |
| V0+ | M5 moteur de règles (R1-R5) + validation CLI + API locale | ✅ implémenté (en avance : pur data, testable sans vidéo) |
| V1 — l'autopsie | M3 synchronisation VOD + M4 clips automatiques | 🔲 stubs documentés (`autopsie/sync`, `autopsie/clip`) |
| V1.5 — le verdict | M7 analyse IA par mort | 🔲 stub (`autopsie/verdict`) |

## Installation

```bash
python3 -m venv .venv && source .venv/bin/activate   # Windows : .venv\Scripts\activate
pip install -e ".[dev]"
```

Prérequis : Python ≥ 3.11. Aucune infra, tout est local (SQLite + fichiers).

## Démarrage rapide

**Sans clé API** — la démo ingère une partie synthétique complète et génère
tous les rapports, pour voir l'outil fonctionner de bout en bout :

```bash
autopsie demo
```

> La démo s'appuie sur `tests/factories.py` : elle suppose un checkout du
> dépôt (pas seulement le paquet installé) — c'est le cas d'usage normal.

**Avec ta clé Riot** (à demander sur https://developer.riotgames.com — clé
« produit personnel » dès la semaine 1, cf. GDD §4) :

```bash
cp config.toml.example config.toml     # ajuster Riot ID / date de début si besoin
export RIOT_API_KEY="RGAPI-..."
autopsie ingest --count 50             # les parties classées depuis `since`
autopsie dashboard                     # tableau de bord HTML → out/dashboard.html
autopsie report --all                  # dossiers d'autopsie par partie
autopsie heatmap                       # heatmap cumulée des morts
autopsie validate EUW1_xxxxxxxxxx      # boucle de validation (1 touche par mort)
```

## Commandes

| Commande | Rôle |
|---|---|
| `autopsie init` | Crée la base et `config.toml` depuis l'exemple |
| `autopsie ingest [--count N]` | Ingestion API Riot (match + timeline) |
| `autopsie ingest --from-files M.json T.json` | Ingestion hors-ligne depuis des DTO sauvegardés |
| `autopsie demo` | Partie synthétique de démonstration, sans réseau |
| `autopsie report [MATCH_ID \| --all]` | Génère `out/<match_id>/autopsie.md` |
| `autopsie dashboard` | **Tableau de bord visuel** : un seul fichier HTML autonome (KPI, graphiques, heatmap, cartes, morts) |
| `autopsie heatmap [--last N]` | Heatmap cumulée `out/heatmap.png` |
| `autopsie validate MATCH_ID` | Validation/correction humaine des tags |
| `autopsie refresh-tags` | Re-applique les règles après recalibrage des seuils |
| `autopsie serve [--port 8877]` | API locale (front React en V1) |

## Le moteur de règles (GDD §6)

Chaque mort reçoit zéro, un ou plusieurs tags candidats avec confiance :

- **R1 — Fight sans enjeu** : isolé (> 2 500 u de tout allié), aucun objectif
  imminent, aucun kill allié dans les ±10 s.
- **R2 — Facecheck / vision** : mort en jungle ennemie sans ward alliée
  récente (< 1 200 u, 90 s).
- **R3 — Position pré-objectif** : mort à plus d'une demi-carte d'un objectif
  qui spawn dans les 45 s.
- **R4 — Dive / gank subi** : mort sous sa propre tour (< 900 u) avec ≥ 2
  ennemis crédités.
- **R5 — Une vague de trop** : mort en lane profonde ennemie (au-delà de la
  T2), seul, hors fenêtre d'objectif. Confiance plafonnée (règle la moins fiable).

Les seuils vivent dans `config.toml` (section `[thresholds]`) et se recalibrent
grâce à la table `corrections` : chaque désaccord humain (tag proposé ≠ validé)
est journalisé. `autopsie refresh-tags` re-taggue tout après ajustement.

**Limitations assumées** (documentées dans `ARCHITECTURE.md`) : les positions
des frames sont à la minute près ; la timeline ne fournit pas la position des
wards (approximée par la position du poseur) ni le flux de dégâts continu —
c'est le périmètre du module M7 (IA) et de l'œil humain.

## Structure

```
autopsie/
  ingest/     M1 — API Riot → modèles normalisés (fonctions pures testées)
  rules/      M5 — géométrie de la Faille, calendrier des spawns, règles R1-R5
  mapping/    M6 — cartes par partie/mort + heatmap (Pillow ; fond Data Dragon optionnel)
  pipeline.py      orchestration DTO → base → tags → images
  report.py        dossiers d'autopsie (Markdown) + rapport global
  cli.py           interface ligne de commande
  api/             API locale FastAPI (lecture + validation)
  sync/ clip/ verdict/   stubs V1/V1.5 (M3, M4, M7)
data/autopsie.sqlite3    base locale (jamais versionnée)
out/                     rapports et images générés
```

## Tests

```bash
python -m pytest -q
```

Toute la suite tourne **sans réseau ni clé API** : les DTO Riot sont
synthétiques (`tests/factories.py`), avec une partie de démonstration dont
chaque mort déclenche une règle précise — la vérité terrain du moteur.

## Garde-fou (GDD §12)

> Le projet est un échec s'il devient plus long de maintenir l'outil que de
> faire des reviews manuelles. À relire avant chaque ajout de feature.
