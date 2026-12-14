# AUTOPSIE — le coach de campagne League of Legends

Ton op.gg personnel + un coach qui te parle : briefing du jour, plan de rush
chiffré, police des mauvaises habitudes en direct, duos mesurés (winrate avec
et sans chaque premade), compagnon in-game vertical (vis-à-vis, conditions de
victoire, rangs du lobby), heatmap de tes morts, et un mot du coach rédigé
après chaque session.

## ⬇️ Installer (3 minutes)

1. **[Télécharger la dernière version](../../releases/latest)** → `autopsie.zip`
2. Dézipper n'importe où, double-cliquer **`Autopsie.exe`**
   *(SmartScreen : « Informations complémentaires → Exécuter quand même » — exe perso non signé, une seule fois)*
3. Une **page d'accueil s'ouvre dans ton navigateur** : ton Riot ID,
   **ta propre clé Riot**, et ton plan en un clic. Ensuite l'appli remonte
   ton historique toute seule et ouvre ton dashboard. Clé
   (gratuite sur [developer.riotgames.com](https://developer.riotgames.com)).
   **Conseil : demande la « Personal API Key »** (*Register Product →
   Personal API Key*) — elle n'expire **jamais**. La clé de dev par défaut
   meurt toutes les 24 h (`--reset-key` pour la renouveler).

L'appli s'auto-installe (Python embarqué officiel), détecte ton pool, adapte
ses cibles à ton rôle et ton rang, et **se met à jour toute seule** à chaque
lancement.

## Ce qu'il y a dedans

- 🗞️ **Le briefing du jour** et 🗣️ **le mot du coach** (rédigé — `--dossier`, ou ta clé API Anthropic)
- 🏁 **Le plan de rush** : LP restants, victoires nettes, rythme requis vs réel
- 🚨 **La police** : STOP en direct sur les champions déficitaires et les duos qui coûtent
- 🤝 **Compagnons de route** : ton winrate avec vs sans chaque coéquipier récurrent
- 🎮 **In-game** : ton vis-à-vis (rang, ton historique contre lui), conditions de victoire, lobby complet
- 🗺️ Heatmap thermique des morts, graphe LP jour par jour, meta du patch embarquée

Tout est détaillé dans [`LISEZMOI.md`](LISEZMOI.md).

— Projet de la bande, codé avec Claude. La première version (août 2026) vit
dans [`archive/`](archive/). Non affilié à Riot Games.
