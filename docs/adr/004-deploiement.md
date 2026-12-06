# 004. Déployer la démonstration sur Render

- Statut : acceptée
- Date : 2026-12-06
- Décideur : Ousmane Sacko

## Contexte

Le jury doit pouvoir ouvrir une URL publique sans dépendre d'un ordinateur ou
du réseau de l'équipe. Le déploiement doit rester dans le budget de 0 €, prendre
en charge le `Dockerfile` du dépôt et rendre disponibles l'interface, l'API et
les données persistantes. L'image doit pouvoir être publiée sans secret.

Le produit est une démonstration : seule la tendance chocolat de Dubaï et
pistache est présentée comme réelle ; les sept autres tendances et leurs
chiffres, volumes et dates sont simulés. Les réponses de verdict et de brief
sont pré-calculées pour éviter de dépendre d'un modèle en production.

L'URL publique inscrite dans la feuille des groupes est
<https://rok-hackathon-app.onrender.com/>. Une vérification effectuée le
2026-12-06 depuis l'environnement de travail a répondu HTTP 503 ; le tech-lead
confirme que le site s'ouvre de son côté. La disponibilité doit être vérifiée
depuis un réseau indépendant avant la présentation.

## Critères

Critères éliminatoires :

- aucun coût obligatoire pour la période de démonstration ;
- service compatible avec le `Dockerfile` du dépôt ;
- URL publique en HTTPS ;
- aucun secret dans le dépôt ou l'image publiée.

Critères de comparaison : nombre de services à configurer, persistance de la
base, disponibilité jusqu'à la démo, effort d'exploitation et facilité de
retour arrière.

## Options

1. **Render Web Service Docker et Render PostgreSQL** : une image sert le front
   compilé et l'API ; PostgreSQL conserve les décisions. Le niveau gratuit du
   Web Service s'endort après une période d'inactivité et la base gratuite
   expire après 30 jours. Cette option réutilise la configuration existante,
   mais nécessite de surveiller l'expiration de la base.
2. **Front statique séparé, API conteneurisée et PostgreSQL managé ailleurs**
   (par exemple Neon) : composants indépendants et choix de base plus large,
   au prix d'une configuration supplémentaire, notamment pour l'adresse de
   l'API et le CORS.
3. **Démonstration locale avec Docker Compose** : sans hébergement payant, mais
   l'URL dépend d'une machine disponible et ne répond pas à l'exigence d'accès
   autonome du jury.

Les limites et tarifs des offres gratuites évoluent. Comparaison consultée en
novembre 2026 : [consignes de déploiement du hackathon](https://learn.glassworks.tech/fullstack-setup/hackathon-semaine-2/deployer#ladr-de-d%C3%A9ploiement)
et [documentation Render](https://render.com/docs/free).

## Décision

Retenir Render pour la démonstration : un Web Service construit le `Dockerfile`
et sert l'interface et l'API sur la même origine ; Render PostgreSQL héberge les
données persistantes. Ce choix correspond à l'URL publique et à la procédure
de déploiement documentées dans le dépôt.

Le service web est déployé manuellement depuis la console Render. Le dépôt ne
suppose pas de déploiement automatique à chaque push. L'URL est celle publiée
dans la [feuille des groupes](https://docs.google.com/spreadsheets/d/1SCEZYm918K5s5m7PxXgHU381Edb3omKy2INmpXSDS6g/edit?usp=sharing).

## Stratégie de déploiement

- **Déclenchement :** déploiement manuel depuis Render après vérification de la
  branche et du commit à publier.
- **Secrets :** `DATABASE_URL` et toute clé éventuelle sont configurés dans
  l'environnement Render, jamais dans le dépôt, le front ou les couches de
  l'image. `.dockerignore` exclut `.env` et `api/.env` n'est pas suivi par Git.
- **Base :** Render PostgreSQL est configuré dans l'environnement du service.
  L'API applique son schéma au démarrage. La date d'expiration de l'instance,
  confirmée dans la console Render, est le 2026-12-31. Une sauvegarde ou
  migration doit être planifiée avant cette échéance.
- **IA :** `AI_DEMO_MODE=true` sert uniquement les réponses validées du cache
  JSON versionné avec le dépôt. Le cache ne contient pas de secret. Une entrée
  absente produit une réponse de secours explicitement signalée ; aucune
  génération en direct n'est requise pour le parcours de démo.
- **Vérification :** contrôler `/api/health`, ouvrir l'URL publique et tester
  un parcours avec réponse pré-calculée ainsi qu'un cas hors cache.
- **Retour arrière :** redéployer depuis Render le dernier déploiement connu
  comme fonctionnel, puis refaire les vérifications ci-dessus.

## Conséquences

- **Positives :** une URL HTTPS unique ; front et API partagent leur origine ;
  les décisions utilisateur sont persistées ; le parcours IA ne dépend pas
  d'un GPU ni d'un fournisseur disponible pendant la présentation.
- **Négatives, à accepter :** le service gratuit peut s'endormir et prendre du
  temps à se réveiller. La base gratuite Render expire le 2026-12-31 et n'a pas
  de sauvegardes automatiques. Le cache doit être généré, relu et versionné
  avant publication.
- **À revoir si :** l'application doit rester disponible au-delà de la période
  de démonstration, recevoir des données réelles ou générer les analyses à la
  demande.
