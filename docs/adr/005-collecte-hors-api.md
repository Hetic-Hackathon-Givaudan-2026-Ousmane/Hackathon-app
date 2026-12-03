# 005. Collecter les tendances hors de l'API, puis lui envoyer des relevés

- Statut : proposée
- Date : 2026-12-03
- Décideurs : à confirmer par l'équipe

## Contexte

L'ADR 002 propose que l'API centralise la collecte. En pratique, les données
utiles ne s'obtiennent pas depuis un conteneur Node :

- TikTok n'expose pas les recherches sans compte. La collecte pilote
  l'application TikTok Studio dans un émulateur Android (adb), lit l'écran par
  l'arbre d'accessibilité et, pour les panneaux absents de cet arbre, par l'OCR
  de macOS (Vision).
- Les liens, vues et partages des vidéos viennent de `yt-dlp`.
- YouTube Shorts, Google Trends, Pinterest Trends, Reddit et TikTok Creative
  Center passent par leurs points d'accès web, avec des limites de débit qui
  imposent des pauses et des reprises.

Ces outils tournent sur le poste d'un membre de l'équipe (émulateur, macOS,
session TikTok) et non sur Render.

## Options

1. Tout collecter dans l'API : impossible pour TikTok (émulateur, OCR macOS) et
   fragile sur Render (adresses IP partagées, limites de débit).
2. Collecter sur un poste avec un outil Python, garder les données brutes en
   local (SQLite) et n'envoyer à l'API qu'un résumé par terme et par plateforme.
3. Faire lire la base SQLite directement par l'API : couple l'API au format
   interne de l'outil et ne fonctionne pas sur Render.

## Décision proposée

Retenir l'option 2 :

- **Outil `tools/collecte/`**, en Python sans dépendance (sauf `yt-dlp` et, pour
  le collecteur web optionnel, Playwright). Il n'est pas lancé par Docker
  Compose ni par l'image de l'API.
- **Données brutes en local** : `tools/collecte/android/data/tracker.db`, non
  versionnée (légendes, comptes, captures d'écran).
- **Résumé envoyé à l'API** par `tools/collecte/sync.py` sur
  `POST /api/collecte` : quelques indicateurs, les trois contenus les plus vus
  et les recherches associées, par terme et par plateforme. L'API les stocke
  dans `collecte_releves` (`db/init/004-collecte.sql`).
- **Jeton partagé `COLLECTE_TOKEN`** pour l'envoi ; sans jeton configuré, la
  route d'envoi est désactivée. La lecture (`GET /api/collecte`) reste publique,
  comme le reste des fiches.
- **Rattachement aux tendances** par `tools/collecte/termes.json` (identifiant de
  `signals.json` vers les termes suivis).
- Aucune planification n'est ajoutée : la collecte se lance à la main.

## Conséquences

- La fiche tendance affiche des chiffres réels, datés, pour les termes collectés
  (aujourd'hui : chocolat de Dubaï et pistache). Les autres fiches restent
  simulées.
- Les indicateurs ne sont pas comparables d'une plateforme à l'autre (valeurs
  relatives pour Google Trends et Pinterest, vues absolues pour TikTok et
  YouTube) ; l'interface les présente séparément, sans score agrégé.
- Le contrat d'envoi est documenté dans `openapi.yaml`. Changer le format des
  relevés impose de mettre à jour `sync.py`, `api/src/collecte.ts` et
  `web/src/passerelle/lib/collecte.ts` ensemble.
- Les conditions d'utilisation des plateformes limitent l'usage de ces données
  au prototype ; elles ne doivent pas être republiées en masse.
