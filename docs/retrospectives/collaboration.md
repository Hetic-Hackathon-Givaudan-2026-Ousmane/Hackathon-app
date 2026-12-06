# Rétrospective : la collaboration

- **Équipe :** ROK 19
- **Auteur :** Ousmane Sacko
- **Date :** 6 décembre 2026

## Le contexte

L’équipe réunissait deux profils Product, Loann et Ryan, trois profils Data/IA, Samy, Ismail et Ömer, et moi-même sur le développement et la coordination technique.

L’objectif était de réaliser Passerelle, un prototype permettant de consulter une tendance alimentaire, d’examiner ses sources, d’obtenir une recommandation et d’enregistrer une décision.

Plusieurs membres Data/IA étaient principalement dans une phase de remise à niveau. Leur participation devait donc associer apprentissage et contribution au projet. Des contraintes personnelles et une absence pour maladie ont également réduit la disponibilité de certains membres.

Ces conditions demandaient un accompagnement et un découpage des tâches que je n’ai pas toujours su suffisamment adapter. Les membres concernés ont néanmoins fait de leur mieux pour contribuer avec les connaissances et le temps dont ils disposaient.

## La chronologie

| Date ou période             | Moment clé                                                                                                                                           |
| --------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- |
| 12–13 novembre 2026         | Travail sur le concept et le premier parcours fonctionnel reliant interface, API, IA et base de données.                                             |
| Fin novembre–début décembre | Préparation du déploiement public et adaptation du fonctionnement de l’IA pour la démonstration.                                                     |
| 2 décembre                  | Renforcement des références, des règles de recommandation et du cache IA. Préparation du cas Dubaï–pistache et des cas simulés matcha et yuzu.       |
| 3 décembre                  | Finalisation de la refonte de la fiche tendance et correction du tri des périodes approximatives. Vérification du build et des 13 tests automatisés. |
| 3–4 décembre                | Relecture des supports de présentation pour distinguer les fonctionnalités du prototype et l’architecture envisagée pour un outil complet.           |

Références :

- [Commit de refonte et de correction de la frise](https://github.com/Hetic-Hackathon-Givaudan-2026-Ousmane/Hackathon-app/commit/8b6bf45706a866dc85c0ac2751b2c2154c927692)
- [Dépôt du projet](https://github.com/Hetic-Hackathon-Givaudan-2026-Ousmane/Hackathon-app)
- [Prototype public](https://rok-hackathon-app.onrender.com/)

## Avec la Data/IA

La collaboration a permis de travailler sur les sources, les limites des données et la distinction entre faits, récits et exemples simulés. Les échanges ont aidé à préciser les informations nécessaires pour justifier une recommandation.

La principale difficulté concernait l’écart entre les compétences disponibles, les objectifs d’apprentissage et les attentes de livraison. La remise à niveau nécessitait du temps, alors que le projet demandait également des contributions rapidement intégrables. Les contraintes de disponibilité ont accentué cette difficulté.

De mon côté, mes explications étaient parfois trop techniques ou insuffisamment découpées. Je n’ai pas toujours vérifié que les attentes étaient comprises ni prévu assez de temps pour accompagner leur réalisation.

Pour sécuriser la démonstration, j’ai concentré l’intégration sur des fiches structurées et des réponses IA pré-calculées et validées. Cela a permis de disposer d’un parcours fonctionnel sur trois tendances. En revanche, la collecte automatique et le RAG sont restés des évolutions à développer.

Cette situation ne traduit pas un manque d’effort des membres Data/IA. Elle montre surtout que notre organisation ne prévoyait pas suffisamment le temps nécessaire à l’apprentissage et à l’intégration.

## Avec le Product

Le travail avec le Product a permis de maintenir un objectif utilisateur clair : aider un analyste à examiner une tendance et à prendre une décision expliquée.

Les retours sur l’interface ont conduit à mieux séparer la recommandation de l’outil et le choix de l’utilisateur. Nous avons également allégé la fiche en rendant les détails accessibles dans des sections dépliables.

Une difficulté a été de maintenir une distinction précise entre la vision du produit complet et les fonctions réellement disponibles. Certaines formulations des supports pouvaient laisser penser que la collecte, la détection des tendances ou les intégrations étaient déjà automatisées.

La relecture technique a permis de clarifier ces points. Le prototype et l’architecture cible ont été présentés séparément. J’aurais toutefois dû formaliser cette distinction plus tôt pour limiter les corrections en fin de projet.

## Mes décisions de tech-lead

**Privilégier un parcours complet.** J’ai donné la priorité à la consultation d’une fiche, à la recommandation, à l’enregistrement d’une décision et à la préparation d’un brief. Ce choix a permis de livrer un parcours démontrable malgré le périmètre réduit.

**Utiliser un cache IA pour la démonstration.** Les réponses pré-calculées ont limité la dépendance au modèle local et à son temps de génération. Leur origine et leurs limites restent visibles dans l’application. Ce choix réduit cependant la couverture aux réponses disponibles et compatibles avec les données.

**Séparer les responsabilités techniques.** L’interface, les appels API, les règles de recommandation et la persistance ont des responsabilités distinctes. Les composants réutilisables, TypeScript et les tests facilitent les modifications et leur vérification.

**Ce que je prendrais autrement.** J’adapterais plus tôt la répartition des tâches aux connaissances et à la disponibilité de chacun. Je définirais des livrables plus petits, avec un exemple et un critère de validation. Je prévoirais également des points d’intégration plus réguliers pour éviter de découvrir trop tard les difficultés.

## La prochaine fois

1. **Définir dès le démarrage les contributions attendues et les besoins d’accompagnement.** Chaque membre dispose d’une première tâche adaptée, avec un livrable et un critère de validation écrits.
2. **Organiser deux points courts d’intégration par semaine.** Chaque point vérifie un résultat concret, identifie les blocages et consigne la prochaine action.
3. **Tenir un tableau partagé “fonctionnel / simulé / prévu”.** Le mettre à jour à chaque revue et l’utiliser pour vérifier les supports avant la présentation.
