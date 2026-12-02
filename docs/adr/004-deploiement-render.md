# 004. Déployer la démonstration sur Render

- Statut : proposée
- Date : 2026-12-01
- Décideurs : à confirmer par l'équipe

## Contexte

La démonstration doit être accessible par une URL, sans dépendre d'un serveur IA
sur le poste de l'analyste. Les décisions et statuts de sources doivent rester
disponibles après le redémarrage du service. Le coût doit rester nul pour la
démonstration, sous réserve des limites des offres gratuites.

## Options

1. Un service web Docker Render servant l'API et le front compilé, avec une
   base PostgreSQL externe et un cache IA inclus dans l'image.
2. Des services séparés pour l'interface, l'API et l'IA : déploiements
   indépendants, mais davantage de configuration et un coût potentiel.
3. Le déploiement uniquement sur un ordinateur local : gratuit, mais dépendant
   de sa disponibilité et inaccessible sans configuration réseau.

## Décision proposée

Retenir l'option 1 pour la démonstration. La base externe contient le journal ;
le cache de réponses validées est versionné avec le code et reconstruit dans
l'image. Les secrets restent dans les variables d'environnement de Render.
Docker Compose et le dev container restent disponibles localement.

## Conséquences

- Positives : une seule URL, pas de fournisseur IA requis pendant la démo, et
  les données PostgreSQL survivent aux redémarrages du service web.
- Négatives : les réponses pré-calculées doivent être générées et revues avant
  déploiement ; le service gratuit s'endort et son disque est éphémère. La base
  Render gratuite expire 30 jours après sa création et ne dispose pas de
  sauvegardes automatiques. La disponibilité jusqu'au 31 décembre n'est pas
  garantie sans planifier la date d'expiration et une sauvegarde ou migration.
- À revoir si : la démo devient une application de production, si la base doit
  vivre plus longtemps ou si les réponses doivent être générées en temps réel.
