# Collecte de tendances

Outil local qui suit des termes de recherche sur plusieurs plateformes et envoie
un résumé à Passerelle. Il tourne sur un poste (macOS), hors Docker : voir
[ADR 005](../../docs/adr/005-collecte-hors-api.md).

| Plateforme             | Méthode                                             | État                                  |
| ---------------------- | --------------------------------------------------- | ------------------------------------- |
| TikTok                 | Application TikTok Studio dans un émulateur Android | Fonctionne                            |
| TikTok (liens, vues)   | `yt-dlp` sur le profil des créateurs                | Fonctionne                            |
| YouTube Shorts         | Points d'accès web de YouTube + `yt-dlp`            | Fonctionne                            |
| Google Trends          | Points d'accès web, sans compte                     | Fonctionne, limité en débit (429)     |
| Pinterest Trends       | Points d'accès web, sans compte                     | Fonctionne                            |
| Reddit                 | OAuth application (`REDDIT_CLIENT_ID`, `_SECRET`)   | Écrit, à tester avec des identifiants |
| TikTok Creative Center | Points d'accès web                                  | Écrit, jamais testé (DNS bloqué)      |

## Contenu

```text
tools/collecte/
├── android/
│   ├── track.py          # Commandes : add, remove, list, run, links, web, report
│   ├── studio_grid.py    # Pilotage de TikTok Studio (recherche, filtres, grille)
│   ├── extras.py         # Panneau « AI Creation Insights », hashtags, recherches associées
│   ├── details.py        # Page vidéo : likes, commentaires, enregistrements, vues
│   ├── links.py          # Liens et compteurs des vidéos via yt-dlp
│   ├── nidump/           # Lecteur d'écran Android (Java, compilé en .dex)
│   └── ocr/              # OCR macOS Vision (Swift, compilé à la première utilisation)
├── sources/              # gtrends, youtube, pinterest, reddit, creative_center
├── web/                  # Collecteur TikTok web (Playwright), optionnel
├── sync.py               # Envoi du résumé vers POST /api/collecte
└── termes.json           # Rattachement des termes aux tendances de Passerelle
```

Les données (`android/data/`, `android/runs/`) et les binaires compilés ne sont
pas versionnés.

## Prérequis

- Python 3.12 (`uv` recommandé), `yt-dlp` dans le `PATH`.
- Pour TikTok : un émulateur Android (testé avec Genymotion, Android 15) joignable
  par `adb` (`ANDROID_SERIAL`, par défaut `127.0.0.1:6555`), l'application
  TikTok Studio connectée, un JDK et les build-tools Android pour
  `nidump/build.sh`, et Xcode Command Line Tools pour l'OCR.

## Utilisation

```bash
cd tools/collecte/android
uv run --python 3.12 --no-project python track.py add "dubai chocolate" "pistachio"
uv run --python 3.12 --no-project python track.py run          # TikTok + liens + sources web
uv run --python 3.12 --no-project python track.py web          # sources web seules, sans émulateur
uv run --python 3.12 --no-project python track.py report
```

Envoyer le résumé à l'API (même valeur que `COLLECTE_TOKEN` dans `api/.env`) :

```bash
cd tools/collecte
uv run --python 3.12 --no-project python sync.py --dry-run
COLLECTE_TOKEN=... uv run --python 3.12 --no-project python sync.py --api http://localhost:3000
```

Un relevé déjà envoyé (même terme, plateforme et date) est remplacé : relancer
`sync.py` ne crée pas de doublon. Seul le résumé quitte le poste ; les légendes
et les séries complètes restent dans la base SQLite locale.

## Limites

- Google Trends et Pinterest donnent des valeurs relatives (0 à 100) propres à
  chaque requête : ne pas les comparer entre deux relevés.
- La recherche TikTok Studio est filtrée sur 24 heures ou une semaine : les
  vidéos suivies sont donc récentes par construction.
- Reddit exige une application OAuth créée par un membre de l'équipe ; ne jamais
  commiter ses identifiants.
