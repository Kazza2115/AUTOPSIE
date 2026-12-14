# AUTOPSIE V1.3 — le coach qui parle

> **Format « tracker de campagne » (0.9)** : page entièrement restructurée
> façon esport dashboard — topbar avec rang coloré aux couleurs LoL et
> compteurs de campagne, **grand graphe de progression LP jour par jour**
> (record et objectif en lignes de mire), **fil des dernières parties**
> (portraits de champions) et tableau par champion. Navigation par
> **onglets** (0.9.1) : *Aujourd'hui* (briefing, mot du coach, rush,
> verdicts — point rouge si un chantier est ouvert), *La campagne*
> (graphe LP, KPI, courbes), *Les parties* (historique + fil), *L'analyse*
> (heatmap, protocole, duos). Le dernier onglet consulté est mémorisé.
> **La scène (1.0)** : les splash arts de TON pool défilent en
> fondu derrière le hero, les panneaux montent en fondu à chaque
> onglet, le graphe LP se trace à l'ouverture. Nécessite internet
> pour les images Riot (sinon fond dégradé sobre).
> D.A. low-poly « Facettes » : indigo, violet, Space Grotesk.

Suit **chacune** de tes parties classées via l'API officielle Riot, en local,
et joue trois rôles : le **tableau de bord** (protocole, forme, horaires,
carte de chaleur de tes morts, cap de fin de saison), le **coach** (pings au
bon moment, stop-loss), et l'**assistant champ select** (tes matchups
personnels, lus en direct dans le client LoL).

## Installation — comme toutes les applis

1. **Dézippe le dossier** où tu veux (ex. `Documents\Autopsie`).
2. **Double-clique `Autopsie.exe`.** C'est tout — littéralement :
   une **page d'accueil s'ouvre dans ton navigateur** (Riot ID, clé,
   plan de campagne en un clic « standard »), puis l'appli **remonte ton
   historique toute seule** (~250 parties, 6-8 min, une seule fois) et
   ouvre ton dashboard. Zéro commande, zéro fenêtre noire à lire.
   - Windows SmartScreen va râler (exe perso, non signé — normal) :
     *Informations complémentaires → Exécuter quand même*. Une seule fois.
   - **Premier lancement** : l'exe installe tout seul son moteur (le Python
     embarqué officiel de python.org, ~11 Mo, dans `python-embed\`) — une
     seule fois, sans admin, sans rien toucher à ton système. Puis il
     demande ton Riot ID et ta **clé API Riot** (gratuite sur
     https://developer.riotgames.com). **Le bon réflexe : demande la
     « Personal API Key »** (*Register Product → Personal API Key*,
     approbation quasi immédiate) — elle n'expire JAMAIS. La clé de
     développement par défaut meurt toutes les 24 h (`--reset-key`
     pour la renouveler si tu restes dessus).
3. À partir de là, **double-clic = tout** : vérification des mises à jour,
   synchro de tes parties, ouverture du dashboard, démarrage du coach.
   (Raccourci dans `shell:startup` pour qu'il se lance avec Windows.)

Sans clé, pour voir le rendu : `autopsie-demo.html` et `conseil-demo.html`.

## L'exe et les mises à jour — comment c'est pensé

Un exe classique fige le code : chaque changement obligerait à recompiler.
Ici, `Autopsie.exe` est une **coquille stable** (lanceur natif + moteur
Python embarqué) et le cerveau `autopsie.py` vit à côté, remplaçable à chaud.

- **Mettre à jour aujourd'hui** : remplace `autopsie.py` par la nouvelle
  version — l'exe exécute toujours le fichier présent. Rien à recompiler,
  jamais. (`Autopsie.exe --maj-seulement` vérifie et s'arrête là.)
- **Mise à jour 100 % automatique** : renseigne une URL dans `update.json`
  (typiquement `https://raw.githubusercontent.com/TONCOMPTE/autopsie/main/`).
  À chaque lancement, comparaison des versions et téléchargement du nouveau
  cerveau tout seul. Le dossier `.github/workflows/` contient l'usine prête
  à l'emploi : posée dans un dépôt GitHub, chaque modification recompile
  même l'exe dans le cloud. Connecte GitHub à Claude : il monte tout ça en
  une session.
- L'exe sait aussi se **bootstrapper** : posé seul avec un `update.json`
  rempli, il télécharge moteur ET cerveau au premier double-clic — idéal
  pour installer sur un deuxième PC (ou chez Dante).

## Partager Autopsie — le coach pour tous

Le logiciel n'est plus câblé sur un joueur : **chacun entre son Riot ID et
obtient sa propre analyse**. Le pool est détecté automatiquement, les cibles
s'adaptent au rôle principal (ADC, jungle, mid, top, support) et au rang, la
campagne (départ → record → palier suivant) se construit toute seule, et le
panneau **« Le verdict du coach »** rend l'analyse en français : chantier
n°1, fuite hors pool, taxe d'apprentissage, usure d'un main, gagnant
silencieux, créneaux horaires, némésis, discipline de session.

Pour partager : envoie le dossier zippé. Chaque personne l'installe dans son
propre dossier et met **sa propre clé API Riot** (les clés sont personnelles
— c'est la règle Riot, et une clé partagée saturerait de toute façon sa
limite de débit). Ça marche pour un jungler ou un support exactement comme
pour un ADC.

## 🗣️ Le coach qui parle (nouveau en 0.7)

Fini les phrases à templates : le coach peut **rédiger** un verdict unique
sur TA session, avec tes chiffres. Deux façons :

1. **Sans rien installer** : `Autopsie.exe --dossier` écrit
   `dossier-coach.md` — tout l'état de ta campagne en une page (rang,
   objectif, 12 dernières parties, duos, signaux, alertes). Colle-le à
   Claude sur claude.ai : il te répond en coach, sur TON cas précis.
2. **Automatique** : mets ta clé API Anthropic dans `config.json` →
   `"claude_api_key": "sk-ant-…"` (créée sur console.anthropic.com ;
   quelques centimes par jour avec le modèle par défaut, claude-haiku-4-5,
   changeable via `"claude_model"`). Le coach rédige alors **Le mot du
   coach** tout seul : à la fin de chaque session (40 min sans nouvelle
   partie) et quand le stop-loss tombe. Affiché en tête du dashboard,
   annoncé par notification. Garde-fou : 3 mots par jour max.

## 🎮 Pendant la partie (nouveau en 0.7)

Dès que ta game commence, une page **En partie** s'ouvre et se met à jour
toutes les 5 secondes (Live Client Data API officielle de Riot, lecture
seule) : tes morts face au contrat, ton CS/min face à ta cible, ta
participation aux kills, et **la consigne du moment** — « dernière vie du
contrat », « farm en retard », « dans le contrat, continue ».

Depuis la 1.2, la page est **verticale** (≈ 480 px, à docker à côté du
jeu) et s'ouvre sur **TON VIS-À-VIS** : sa carte de chargement officielle,
son rang, son winrate saison, TON historique contre son champion, et le
plan de lane selon sa classe. Suivent **LES CONDITIONS DE VICTOIRE** de la
partie — ton plan de champion (ton pool est écrit à la main, le reste par
classe) ajusté à leur composition (2+ tanks, assassins, poke) — puis
**le tableau de partie** façon Porofessor : les dix
joueurs du lobby avec portrait, champion, **rang SoloQ coloré, winrate
saison et 🔥 de série** (récupérés avec ta clé Riot ~30 s après le début
de partie), le K/D/A en direct, et pour chaque ennemi **ton historique
personnel contre son champion** + son tier dans la meta. Ta ligne est
surlignée. (En champ select SoloQ, Riot anonymise les adversaires — le
tableau se remplit donc au lancement de la partie, comme partout.)

## 📊 La meta embarquée (nouveau en 0.7)

Le 26.24 est le **dernier patch de la saison** : la meta est figée jusqu'au
6 janvier. Elle est donc livrée dans `meta.json` (tiers ADC et jungle
vérifiés du 26.24) et la champ select affiche le **tier du patch** de ton
pick et de chaque ennemi visible, à côté de tes winrates personnels. Et si
tu hovers un pick **hors protocole en plein rush**, un bandeau 🛑 STOP
s'affiche en plein écran de conseil. Le fichier est éditable : ajoute
TOP/MID/SUPPORT avec la même structure si tu veux.

## 🎙️ L'entretien du coach (nouveau en 0.6)

Au premier lancement, l'appli te pose cinq questions : **ton objectif**
(atteindre un palier · battre ton record de la saison · pure discipline,
sans course aux LP), ta date limite, tes budgets de parties (semaine /
week-end), ton couvre-feu, ton mot d'ordre. Puis elle **se construit
autour** : le plan chiffré, le briefing, les pings et la police s'alignent
sur TA campagne. Un ADC qui vise Diamant, un jungler qui veut battre son
record et un support qui veut juste jouer propre n'ont pas le même
dashboard. Pour refaire l'entretien : `Autopsie.exe --objectif`.

## 🗞️ Le briefing du jour (nouveau en 0.6)

En tête du dashboard, le coach t'écrit — en français, pas en grille de
chiffres : jour de campagne et jours restants, bilan d'hier (parties et
LP), fenêtres et budget d'aujourd'hui, consignes de picks et de ban, et
l'état d'esprit du jour selon ta forme (série à protéger, ou bloc court
pour couper une spirale). En mode discipline, il suit ta **série propre**
(parties d'affilée sous ta cible de morts) au lieu des LP. Le coach te
prévient par notification quand le briefing du jour est prêt.

## 🏁 Le mode RUSH (nouveau en 0.5.1)

Le plan de fin de saison, chiffré en direct. Un panneau en tête du dashboard
calcule tout depuis ton rang actuel : **jours de jeu restants, LP restants,
victoires nettes nécessaires (à ±20 LP), rythme requis en LP/jour, ton rythme
réel depuis le départ du rush**, et ton budget de parties du jour
(6 en semaine, 10 le week-end par défaut). L'objectif par défaut est le
palier au-dessus de ton rang (Émeraude → Diamant, Diamant → Master…).

Le coach suit le même plan : rappel du **bloc principal à 16h25** en semaine,
rappels des **blocs week-end à 10h45 et 17h**, **couvre-feu à 20h30**
(dernière partie puis on ferme), stop-loss à 2 défaites de suite, et toast
quand le **budget du jour** est atteint.

Tout est réglable dans `config.json` :

```json
"rush": {
  "actif": true,
  "objectif": "DIAMOND",
  "fin": "2027-01-06",
  "budget_semaine": 6,
  "budget_weekend": 10,
  "couvre_feu": "20:30",
  "mot_d_ordre": "Jinx > Tristana · Vayne si 2+ tanks · zéro découverte"
}
```

(`"actif": false` pour le couper hors période de rush.)

## Les trois modes

**Le dashboard** (s'ouvre au lancement, se régénère en continu). KPI face
aux cibles (morts ≤ 5, CS ≥ 7,3, KP ≥ 55 %), tendance des morts, winrate
par heure, rail de campagne (départ É4 38 → record É2 54 → Diamant), chaque
partie une par une avec audit automatique du protocole (autofill détecté via
ta vraie position, donc pardonné). La **carte de chaleur** montre où tu
meurs : bouton *Chaleur* pour les zones, *Points* pour le détail au survol.
Et le panneau **Compagnons de route** (nouveau en 0.5.2) : tes coéquipiers
récurrents — des premades, presque à coup sûr — avec ton winrate AVEC eux
contre SANS eux. Le débat « les duos me coûtent-ils ? » se règle en chiffres ;
le verdict du coach s'en mêle (*le duo qui coûte* / *le duo qui porte*).
Lance `--deep 300` une fois pour le mesurer sur toute la saison.

**Le coach** (démarre avec l'exe ; laisse la fenêtre ouverte). Notifications
Windows :
- *"C'est ton créneau en or"* à 16h25 en semaine (modifiable dans
  `config.json` : `rappel_heure`, `rappel_jours`) ;
- *"Deux défaites de suite"* → stop-loss du protocole, détecté quelques
  minutes après la 2e défaite ;
- *"Budget atteint"* → quota du jour rempli (4 parties, ou le budget du
  rush si le mode est actif) ;
- les pings du **rush** : blocs week-end et couvre-feu (voir plus haut) ;
- la **police du rush** (nouveau en 0.5.3) : STOP en direct dès qu'une
  pratique contre-productive apparaît dans tes parties du jour — champion
  hors pool déficitaire, champion quasi neuf joué en classée, deux hors
  pool dans la journée, duo historiquement coûteux relancé, duo du jour
  qui ne prend pas (≤ 33 % sur 3+ parties ensemble). Une alerte par
  motif et par jour, pas de spam.
Resynchronisation automatique toutes les 5 min, dashboard toujours à jour.

**L'assistant champ select** — inclus. Dès que tu entres en champ select,
une page s'ouvre et se met à jour toute seule : ton pick et son statut
protocole, **tes** winrates contre chaque adversaire (pas la moyenne
mondiale — les tiens), ton bilan contre les ennemis visibles, et le **ban
conseillé** (ta némésis statistique). Lecture seule du client (LCU), le
même principe local que Porofessor/Blitz.

> Pour des matchups fiables, construis l'historique une fois :
> `Autopsie.exe --deep 300` (≈ 7 min, remonte ~300 parties).

## Commandes (tout passe par l'exe)

```
Autopsie.exe                 maj + synchro + dashboard + coach
Autopsie.exe --deep 300      construit l'historique des matchups
Autopsie.exe --demo          pages de démonstration, sans clé
Autopsie.exe --reset-key     nouvelle clé API
Autopsie.exe --objectif      refaire l'entretien (l'appli se reconstruit)
Autopsie.exe --dossier       écrit dossier-coach.md, à coller à Claude
Autopsie.exe --maj-seulement vérifie la mise à jour et s'arrête
Autopsie.exe --watch 10      synchro seule, sans pings
```

## Limites honnêtes

- Exe non signé → avertissement SmartScreen au premier lancement (normal).
- Notifications toast = Windows (ailleurs : affichage console).
- Les counters *globaux* du patch n'ont pas d'API publique : l'assistant
  affiche **tes** matchups (plus utiles à ton niveau) + un lien op.gg.
- La clé de DÉVELOPPEMENT Riot expire en 24 h — mais la **Personal API
  Key** (même site, Register Product) n'expire jamais : prends-la et la
  corvée disparaît. Le coach prévient quand une clé meurt.
- Le coach s'auto-calibre : pool détecté depuis tes parties, cibles selon
  ton rôle principal et ton rang. Pour forcer la main : `"pool": [...]` et
  `"pool_situationnels": [...]` dans `config.json`.

## Fichiers

`Autopsie.exe` (lanceur natif) · `autopsie.py` (le cerveau, remplaçable à
chaud) · `launcher.py` (pilote maj + démarrage) · `lanceur.c` (source de
l'exe) · `update.json` (source des mises à jour) · `version.json` ·
`.github/workflows/` (usine à exe pour GitHub) · `forge-exe.bat` /
`autopsie.bat` / `coach.bat` (secours, facultatifs) · `python-embed\`
(moteur, auto-installé) · `autopsie.db` (ta base) · `meta.json` (la meta
du patch, éditable) · `autopsie.html` / `conseil.html` / `ingame.html` /
`dossier-coach.md` (générés) · `config.json` (ton ID + tes clés — ne le
partage pas) · `champions.json` (cache Riot Data Dragon).

V1.3 — reste du GDD (clips vidéo, verdict par mort) à construire
par-dessus. Non affilié à Riot Games.
