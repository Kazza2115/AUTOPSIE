# AUTOPSIE — GDD v1.0
### Outil de review total semi-automatique pour ADC solo queue
*Joueur cible : Somalien Affamé#STP · EUW · ADC (Vayne / Jinx / Smolder) · Émeraude → Diamant*
*Document de conception — août 2026*

---

## 1. Vision

Après chaque partie classée, l'outil produit en moins de deux minutes de traitement une **autopsie complète de la partie** : chaque mort est extraite en clip vidéo, replacée sur la carte, enrichie de son contexte chiffré (or, position des alliés, objectifs en jeu) et pré-taggée avec sa cause probable. Le joueur ne fait que valider, corriger et lire le verdict. Sur 15 à 30 parties, l'outil révèle le pattern d'erreur dominant et mesure la progression vers les cibles (≤ 5 morts, ≥ 7,3 CS/min, ≥ 55 % KP).

La review d'une partie passe de 30 minutes de scrubbing vidéo à **moins de 5 minutes de validation guidée**.

## 2. Ce que l'outil est — et n'est pas

L'outil **est** un moteur d'analyse post-game personnel, local, mono-joueur, construit sur les données officielles de l'API Riot, la VOD servant de couche d'illustration synchronisée. Il **n'est pas** : un op.gg personnel (pas de base de millions de parties — les benchmarks d'élo restent une extension optionnelle en V2), un système de vision par ordinateur qui « comprend » la vidéo, un overlay temps réel en jeu (zone réglementée par Riot ; tout se passe après la partie, ce qui est conforme), ni un produit SaaS multi-utilisateurs.

## 3. Principe d'architecture fondateur

> **API-first, vidéo-seconde.** L'API Riot sait déjà *tout ce qui s'est passé* et *quand*. La vidéo n'a qu'une seule responsabilité : montrer *à quoi ça ressemblait*. Le seul pont entre les deux mondes est un unique nombre : l'offset de synchronisation entre l'horloge du jeu et le timestamp de la VOD.

Toute fonctionnalité qui violerait ce principe (extraire une stat depuis les pixels alors qu'elle existe dans la timeline) est rejetée par défaut.

## 4. Sources de données

**API Riot (officielle, gratuite, clé personnelle).** Endpoints utilisés : `account-v1` (Riot ID → PUUID), `match-v5/matches/by-puuid/.../ids` (liste des parties), `match-v5/matches/{id}` (scoreboard complet : KDA, CS, or, dégâts, vision, participation de chaque joueur), `match-v5/matches/{id}/timeline` (le trésor : frames par minute avec position x/y, or, CS et XP de chaque joueur ; événements horodatés : CHAMPION_KILL avec coordonnées, WARD_PLACED / WARD_KILL, ELITE_MONSTER_KILL, BUILDING_KILL, ITEM_PURCHASED). Contrainte : clé de développement à ~20 req/s renouvelable toutes les 24 h ; clé « produit personnel » à demander dès la semaine 1 (délais de validation actuellement de plusieurs semaines).

**VOD locale.** Enregistrée par un outil existant (OBS, Insights Capture, Replays.lol) dans un dossier surveillé. Aucun code d'enregistrement à écrire. 1080p/30fps suffit largement (~1,5-2 Go par partie ; purge automatique des VOD > 30 jours, les clips de morts sont conservés).

**Saisie humaine.** Validation/correction des tags de mort (un clic), note libre optionnelle. C'est le « semi » du semi-automatique — et c'est voulu : la correction humaine calibre les règles au fil du temps.

## 5. Modules et faisabilité

| # | Module | Rôle | Techno | Faisabilité | Effort |
|---|--------|------|--------|:-----------:|--------|
| M1 | Ingestion Riot | Récupérer match + timeline après chaque partie | Python + riotwatcher | **10/10** | 1 soirée |
| M2 | Capture VOD | Enregistrement automatique des parties | OBS / Insights (existant) | **10/10** | 0 (config) |
| M3 | Synchronisation | OCR de l'horloge du jeu → offset VOD/partie | OpenCV (ROI fixe) + template matching sur les chiffres | **8/10** | 1-2 soirées |
| M4 | Auto-clipping | Découper [T-20 s → T+5 s] pour chaque mort | ffmpeg (`-ss/-t`, copie de flux) | **9/10** | 1 soirée |
| M5 | Moteur de règles | Pré-tagger la cause de chaque mort depuis la data | Python pur (voir §6) | **8/10** | 1 week-end |
| M6 | Cartographie | Morts et trajets rendus sur l'image de la carte ; heatmap cumulée | Coordonnées timeline (~0-15000²) → PNG de la Faille | **9/10** | 1 soirée |
| M7 | Verdict IA | Analyse multimodale de chaque mort : frames du clip + contexte chiffré → diagnostic | API Claude (vision), 5-8 frames par mort | **7/10** | 1 week-end |
| M8 | Tracking minimap par CV | Suivre les 10 champions depuis les pixels de la minimap | CNN type « DeepLeague » | **3/10** | hors scope V1 |
| M9 | Compréhension vidéo totale | Détecter les erreurs sans API, depuis la VOD seule | recherche | **2/10** | rejeté (§3) |

**Lecture honnête des risques.** M3 est le seul vrai risque technique du projet : l'échelle du HUD varie selon les réglages du joueur. Mitigation : étape de calibration unique (l'utilisateur encadre l'horloge une fois), échantillonnage d'une dizaine de frames et prise de l'offset médian ; les pauses de partie (rares en soloQ) invalident l'offset constant et déclenchent un fallback manuel. M5 produira des faux positifs les deux premières semaines : c'est le rôle de la boucle de validation humaine de resserrer les seuils. M7 dépend de la qualité du prompt et coûte quelques centimes par partie ; il est optionnel par mort (bouton « demander le verdict »).

## 6. Moteur de règles v1 — le cœur du semi-automatique

Chaque mort reçoit zéro, un ou plusieurs tags candidats, avec un score de confiance. Seuils initiaux à calibrer sur les 15 premières parties.

**R1 — Mort isolée sans enjeu.** Distance au plus proche allié > 2 500 unités (frame de la minute concernée) ET aucun spawn de drake/Baron/Héraut dans les 60 s suivantes ET aucun kill allié dans les ±10 s. → tag « Fight sans enjeu ». *Limite connue : les positions des frames sont à la minute près ; approximation assumée, affinée par les événements adjacents.*

**R2 — Facecheck / vision.** Mort dans un quadrant de jungle ennemie ET aucun WARD_PLACED allié à < 1 200 unités dans les 90 s précédentes. → tag « Facecheck / vision ».

**R3 — Position pré-objectif.** Mort dans les 45 s précédant un spawn de drake/Baron, à plus d'une demi-carte de l'objectif. → tag « Position pré-objectif » (variante du tag teamfight).

**R4 — Dive subi.** Mort à < 900 unités de sa propre tour avec ≥ 2 ennemis crédités (killer + assists). → tag « Dive / gank subi ».

**R5 — Overstay.** Mort en zone de lane profonde ennemie (tour T2+) sans allié à proximité, hors fenêtre d'objectif. → tag « Une vague de trop ». *Règle la moins fiable du lot ; confiance plafonnée à moyenne.*

**Non détectable par la data seule** (assumé) : le « burst subi vs mort à petit feu », les esquives ratées, le positionnement fin en teamfight. La timeline ne contient pas le flux de dégâts continu — c'est précisément le périmètre du module M7 (l'IA regarde le clip) et de l'œil humain. Le tag « Misplay mécanique » reste donc majoritairement manuel/IA.

**Boucle d'apprentissage.** Chaque correction humaine (tag proposé ≠ tag validé) est journalisée. Une revue mensuelle des désaccords ajuste les seuils. Pas de ML nécessaire en V1 : des règles bien calibrées sur un seul joueur battent un modèle générique.

## 7. Pipeline d'une partie (séquence nominale)

La partie se termine → le watcher détecte la nouvelle VOD dans le dossier surveillé et interroge l'API Riot (polling toutes les 2 min) → match + timeline sont ingérés et normalisés en base → M3 calcule l'offset de synchronisation → M5 tagge chaque mort, M6 génère la carte de la partie → M4 découpe un clip par mort → l'interface affiche la partie sous forme de « dossier d'autopsie » : une carte par mort (clip, position sur la carte, contexte chiffré, tag proposé) → le joueur valide/corrige en un clic par mort, demande le verdict M7 sur les morts ambiguës → les KPI et le pattern global se mettent à jour. Temps machine estimé : < 2 min. Temps humain : < 5 min.

## 8. Modèle de données (SQLite locale)

`matches` (id, date, patch, champion, résultat, durée, kda, cs_min, kp, dmg_share, vision, offset_sync) ; `deaths` (id, match_id, game_ts, x, y, killer, assists, gold_diff_minute, dist_allié_min, tags_proposés, tag_validé, confiance, clip_path, verdict_ia) ; `frames_perso` (match_id, minute, x, y, gold, cs, xp — uniquement les frames du joueur, pas les 10) ; `corrections` (death_id, tag_proposé, tag_validé, date). Une partie ≈ 60 lignes au total : SQLite locale suffit sans discussion ; Supabase reste une option si accès multi-appareils souhaité plus tard.

## 9. Stack technique

Python 3.12 (riotwatcher, ffmpeg-python, OpenCV, Pillow), SQLite, FastAPI pour l'API locale, front réutilisé et étendu depuis « Le Test des 30 » (React — les cibles fixes deviennent des données live, l'onglet saisie devient l'onglet validation). API Claude pour M7. Tout tourne en local sur le PC de jeu ; zéro infra, zéro coût serveur.

## 10. Roadmap

**V0 — la preuve (1 week-end).** M1 + M6 : ingestion des 50 dernières parties, première heatmap personnelle des morts, fiches de contexte par mort. Aucune vidéo. *Critère : « je vois où je meurs » sur données réelles.*

**V1 — l'autopsie (3-4 week-ends).** M3 + M4 + M5 : synchronisation, clips automatiques, pré-tags par règles, interface de validation. *Critère : review complète d'une partie en < 5 min, ≥ 70 % des morts correctement pré-taggées (mesuré par le taux de validation sans correction).*

**V1.5 — le verdict (1 week-end).** M7 : analyse IA par mort + synthèse de partie calibrée sur le profil et l'historique.

**V2 — extensions (optionnel).** Benchmarks d'élo via crawl Émeraude/Diamant (le « op.gg personnel » redevient une brique, pas le projet), analyse des fights gagnés (pas seulement les morts), export de compilations « mes 10 morts du mois par catégorie ».

**Hors scope définitif** : M8/M9, temps réel en jeu, multi-utilisateurs.

## 11. Coûts et prérequis

Infra : 0 €. API Riot : gratuite (clé personnelle à demander semaine 1). API Claude (M7) : ~2-5 €/mois à raison de 5 morts analysées × ~6 frames par partie. Stockage : ~50 Go tampon VOD avec purge à 30 jours, clips conservés (~10 Mo/mort). Prérequis : OBS ou Insights configuré, Python installé, une soirée de calibration initiale (ROI horloge, dossier surveillé, clé API).

## 12. Critères de succès du projet

Le projet est un succès si, après 30 parties : la review par partie tient sous 5 minutes ; au moins 70 % des morts sont pré-taggées correctement ; le leak n°1 est identifié avec un volume statistique suffisant (≥ 25 morts taggées) ; et la moyenne de morts/partie a une tendance mesurablement descendante. Le projet est un échec s'il devient plus long de maintenir l'outil que de faire des reviews manuelles — c'est le garde-fou anti-usine à gaz, à relire avant chaque ajout de feature.
