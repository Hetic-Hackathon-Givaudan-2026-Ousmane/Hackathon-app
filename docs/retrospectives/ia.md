# Rétrospective : l’IA

- **Équipe :** ROK 19
- **Auteur :** Ousmane Sacko
- **Période :** novembre–décembre 2026

## Ce que j’ai appris

J’ai appris qu’une réponse bien rédigée par un modèle n’est pas nécessairement fiable. Sa qualité dépend des données fournies, des consignes et des contrôles réalisés après la génération.

Pour Passerelle, les prompts devaient limiter les réponses aux informations présentes dans les fiches. Nous avons demandé au modèle de citer les sources, de signaler les informations manquantes et de distinguer les faits des hypothèses. Ces consignes ne suffisaient pas seules : des validations dans le code et une relecture restaient nécessaires.

J’ai également appris à distinguer la validation technique d’une réponse et sa pertinence métier. Un JSON peut respecter le format attendu tout en contenant une justification insuffisante. Il faut donc vérifier la cohérence entre le verdict, ses preuves et ses réserves.

Enfin, les essais avec les modèles locaux m’ont montré l’importance du temps de réponse. Les problèmes de délai ont conduit à utiliser des réponses pré-calculées pour rendre la démonstration plus stable.

## Ce que j’ai construit pour la Data/IA, ou avec elle

J’ai développé l’intégration entre l’interface et le traitement IA à travers une API Express, avec deux opérations principales : proposer un verdict et préparer un brief.

J’ai défini les formats de réponse attendus et ajouté des contrôles sur leur structure, les chiffres cités et les règles métier. Par exemple, une proposition « Suivre » peut être ramenée à « Observer » lorsque les conditions prévues ne sont pas remplies.

J’ai mis en place un cache JSON conservant les réponses, le modèle utilisé, la date de génération et les empreintes des données et des prompts. Ces empreintes permettent de détecter les entrées devenues incompatibles après une modification.

L’intégration a été vérifiée sur trois tendances : Dubaï–pistache, matcha et yuzu, avec un verdict et un brief pour chacune. Les deux dernières sont présentées comme des cas simulés.

Le déploiement sur Render permet de consulter ces réponses sans dépendre du serveur Ollama local. L’interface indique leur provenance et signale les réponses de secours. La collecte automatique et le RAG sont restés des évolutions prévues.

## Mes nouvelles compétences en IA

Au début du projet, je ne maîtrisais pas l’ensemble du parcours nécessaire pour intégrer un modèle dans une application. J’ai progressé sur :

- l’utilisation d’un modèle local avec Ollama et son appel depuis une API ;
- la rédaction de prompts avec un format de sortie et des contraintes explicites ;
- la validation des réponses avant leur affichage ;
- la gestion des délais, des erreurs et des réponses de secours ;
- la génération et l’invalidation d’un cache ;
- l’évaluation de la cohérence entre une réponse, ses sources et les règles métier.

Ces acquis concernent principalement l’intégration et le contrôle d’un modèle existant. Je n’ai pas entraîné de modèle pendant ce projet.

## L’IA dans de futurs projets

L’IA apporte de la valeur lorsqu’elle aide à synthétiser des informations ou à préparer un texte que l’utilisateur peut relire. Dans Passerelle, elle sert à formuler une recommandation expliquée et un brouillon de brief à partir d’informations structurées.

En revanche, son utilisation doit être comparée à une solution plus simple. Un calcul de délai, une validation de format ou une règle de décision explicite peuvent être réalisés directement dans le code, avec un résultat plus prévisible.

Pour un prochain projet, je commencerais par identifier la tâche précise confiée au modèle, les données disponibles et les critères de réussite. Je mesurerais ensuite la qualité obtenue, le temps de réponse et le coût avant d’élargir son utilisation.

## L’IA pour coder

J’ai utilisé Claude Code pour m’aider à développer et corriger l’application, ainsi que ChatGPT pour analyser des retours techniques, préparer des consignes et relire les explications du projet.

Cette aide a été utile pour travailler sur les composants React, les validations de l’API, le cache et les tests. Elle a aussi facilité les modifications successives de la fiche tendance.

Cependant, certaines propositions ont nécessité plusieurs corrections. Par exemple, la première synthèse pouvait produire une phrase trop vague pour expliquer le verdict. La confirmation d’enregistrement apparaissait également avant que la sauvegarde soit réellement confirmée par l’API.

Ces cas m’ont montré que je devais vérifier le comportement obtenu, même lorsque le code semblait cohérent. Les contrôles ont inclus la lecture des modifications, le lint, le formatage, la compilation, les tests automatisés et des vérifications dans le navigateur. Au point de contrôle du 3 décembre, les treize tests automatisés passaient, sans couvrir pour autant tous les parcours possibles.

Je retiens que l’IA accélère la production de code, mais que je reste responsable de sa compréhension, de son intégration et de sa validation.

## Les risques à surveiller, en tech-lead

| Risque observé                                                            | Contrôle à prévoir                                                     |
| ------------------------------------------------------------------------- | ---------------------------------------------------------------------- |
| Une réponse convaincante repose sur des preuves incomplètes.              | Vérifier les références et conserver les incertitudes visibles.        |
| Le verdict affiché et sa justification peuvent manquer de cohérence.      | Tester leur cohérence après application des règles métier.             |
| Une réponse respecte le format sans être utile à l’utilisateur.           | Ajouter une évaluation humaine sur des cas représentatifs.             |
| La génération dépasse le délai acceptable.                                | Mesurer les temps de réponse et prévoir un repli explicite.            |
| Un changement de fiche ou de prompt rend le cache obsolète.               | Vérifier les empreintes et régénérer les entrées concernées.           |
| Le code généré annonce un succès trop tôt.                                | Tester l’attente, le succès et l’échec réel de l’API.                  |
| La présentation attribue au prototype des fonctions seulement envisagées. | Tenir une liste partagée des fonctions réalisées, simulées et prévues. |

Pour une prochaine équipe, je définirais ces contrôles dès le début, avec des critères communs de validation. Cela permettrait de répartir plus clairement le travail entre préparation des données, intégration technique et évaluation des résultats.
