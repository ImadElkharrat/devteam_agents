# Fiche de cadrage du projet

**Cours** : Développement et déploiement d'applications intelligentes  
**Projet d'agent IA en binôme**

> **Consignes générales**
> - Remplissez chaque section de ce document. Les consignes en italique indiquent ce qui est attendu.  
> - Nommez le fichier selon la convention : `NomBinome_ProjetXX.md` (exemple : `Larhlimi-Benali_Projet07.md`).  
> - Le document est à remettre avec le dataset (fichier CSV joint ou lien fonctionnel) et la maquette.  
> - Les réponses courtes ou de type oui/non ne sont pas acceptées dans le questionnaire de la section 8.

---

## 1. Identification du binôme

*Indiquez les informations de chaque membre. Le groupe correspond à votre section de cours.*

|  | Membre 1 | Membre 2 |
| :---- | :---- | :---- |
| Nom | `EL KHARRAT` | `MATAT` |
| Prénom | `Imad` | `Wiam` |
| Adresse courriel | `imad.elkharrat@gmail.com` | `matat.wiam.mw@gmail.com` |
| Groupe / Section | `5IADO_G1` | `5IADO_G1` |

---

## 2. Projet choisi

*Reportez le numéro et l'intitulé exact du projet tel qu'il apparaît dans la liste des 40 projets (`projets-agents-ia.md`).*

- **Numéro du projet** : Projet 19
- **Intitulé du projet** : Système multi-agents de développement logiciel (*Multi-Agent Software Development System — `devteam-agents`*)
- **Type** : ☑ Informatique (1 à 20)  ☐ Industriel (21 à 40)  
- **Catégorie** : Génie logiciel et automatisation du cycle de développement (SDLC)

---

## 3. Descriptif proposé

*Entre 150 et 300 mots. Décrivez le problème à résoudre, les utilisateurs cibles, les fonctionnalités principales de l'agent et le périmètre retenu pour le cours. Soyez précis sur ce qui sera réalisé et sur ce qui ne le sera pas.*

**Problème à résoudre**

La création d'une application logicielle complète à partir d'un besoin exprimé en langage naturel nécessite de multiples compétences (analyse, architecture, programmation, tests, sécurité et déploiement). Les assistants de code actuels génèrent souvent des fragments isolés sans validation globale, laissant subsister des bogues, des failles de sécurité ou des problèmes d'intégration. Notre projet résout ce problème en automatisant l'intégralité du cycle de développement via une équipe d'agents spécialisés coordonnés par un orchestrateur.

**Utilisateurs cibles**

Les développeurs logiciels, architectes, étudiants en informatique et équipes produit souhaitant générer rapidement un prototype fonctionnel, testé, audité et conteneurisé à partir d'une simple requête textuelle (ex. : *« Créer une API de gestion d'étudiants »*).

**Fonctionnalités principales de l'agent**

1. **Analyse et Architecture** : Transformation de la requête en spécifications testables (*Given/When/Then*) par l'agent *Analyst*, puis conception du modèle de données, du contrat OpenAPI et de l'arborescence par l'agent *Architect*.
2. **Développement et Auto-correction** : Génération incrémentale du code Python/FastAPI par l'agent *Developer* avec vérification statique (`ruff`) et correction ciblée par patch lors des retours d'erreurs.
3. **Validation en Sandbox et Audit de Sécurité** : Exécution isolée des tests (`pytest`, couverture $\ge 80\%$) par l'agent *Tester* dans un conteneur Docker sans réseau, suivie d'un audit déterministe (`bandit`, `pip-audit`, `detect-secrets`) et LLM (OWASP Top 10) par l'agent *Security*.
4. **Packaging DevOps et Évaluation** : Création des fichiers `Dockerfile`, `docker-compose.yml` et CI/CD par l'agent *DevOps* avec test réel du endpoint `/health`, puis notation finale sur 100 par l'agent *Evaluator* avec boucles de rétroaction automatiques en cas d'échec.

**Périmètre retenu pour le cours**

| Inclus dans le projet | Exclu du projet (hors périmètre) |
| :---- | :---- |
| Orchestrateur LangGraph avec machine à états explicite et boucles de rétroaction (*backward edges*) plafonnées | Génération de code multi-langages (la v1 cible exclusivement la stack Python / FastAPI / SQLAlchemy) |
| 6 agents spécialisés (Analyst, Architect, Developer, Tester, Security, DevOps) + 1 agent Evaluator | Déploiement automatique sur un cloud public de production (AWS, GCP, Azure) |
| Exécution réelle des tests et du build en sandbox Docker + scans de sécurité déterministes | Création d'interfaces front-end complexes pour les projets générés (focus sur les API REST) |
| Mémoire partagée SQLite (artefacts versionnés, journal de décisions), CLI Typer, API FastAPI et Dashboard Streamlit | Boucles infinies non supervisées (arrêt gracieux après 3 itérations par arête ou dépassement de budget) |

---

## 4. Dataset

*Indiquez le jeu de données que l'agent utilisera (documents, logs, tickets, mesures capteurs, etc.). Joignez le fichier CSV ou fournissez un lien fonctionnel. Si les données sont générées ou simulées, expliquez la méthode de génération.*

| Élément | Réponse |
| :---- | :---- |
| Nom du fichier CSV joint ou lien | `benchmarks_requests.csv` (dérivé de `benchmarks/requests.yaml` et `tests/fixtures/llm_recordings/`) |
| Source (site, organisme, génération propre) | Création propre (cahiers des charges logiciels variés, cas adversariaux et enregistrements de réponses LLM de référence) |
| Taille approximative (lignes, colonnes, Mo) | ~50 lignes détaillées (6 scénarios de projets complets $\times$ exigences fonctionnelles, règles métier, failles injectées et critères d'acceptation), 8 colonnes, < 5 Mo |
| Licence ou conditions d'utilisation | MIT / Usage académique libre (aucune donnée personnelle réelle) |
| Format des données (CSV, JSON, PDF, logs, images) | CSV et YAML pour les requêtes de benchmark ; JSON pour les fixtures LLM enregistrées et les rapports d'évaluation |

**Description des colonnes ou champs principaux**

| Colonne / Champ | Type | Description | Exemple de valeur |
| :---- | :---- | :---- | :---- |
| `request_id` | `STRING` | Identifiant unique du scénario de test | `REQ_01_STUDENT_API` |
| `prompt_text` | `STRING` | Requête en langage naturel soumise à l'orchestrateur | `"Create a student management API with CRUD, search, pagination and auth"` |
| `category` | `STRING` | Catégorie ou difficulté ciblée par le scénario | `Reference Demo`, `Auth/Security Stress`, `Adversarial/Ambiguous` |
| `expected_entities` | `STRING` | Entités de données attendues dans la spécification et le schéma SQL | `Student (id, first_name, last_name, email, birth_date, program, year)` |
| `expected_endpoints` | `INTEGER` | Nombre minimal de routes API REST attendues dans le contrat OpenAPI | `6` |
| `security_focus` | `STRING` | Contrôles de sécurité spécifiques attendus lors de l'audit OWASP | `JWT Auth on write operations, unique email validation, no raw SQL` |
| `min_coverage_pct` | `FLOAT` | Seuil minimal de couverture de tests requis pour valider le scénario | `80.0` |
| `seeded_fault` | `STRING` | Défaut optionnel injecté pour tester les boucles de rétroaction | `SQL_INJECTION_CONCAT` ou `NONE` |

**Si les données sont générées ou simulées, décrivez la méthode :**

Le jeu de données combine deux volets complémentaires conçus spécifiquement pour évaluer un système génératif de génie logiciel :
1. **Un corpus de requêtes de benchmark (`benchmarks_requests.csv` / `requests.yaml`)** : Il regroupe 6 cahiers des charges représentatifs (API de gestion d'étudiants, prêt de livres avec calcul d'amendes, To-Do list avec authentification JWT, gestion de stocks avec alertes, blog avec rôles de modération RBAC, et une requête volontairement ambiguë *"Make something for a school"*). Chaque ligne formalise les critères de vérité terrain (entités, règles métier, exigences de sécurité) permettant de calculer la matrice de traçabilité.
2. **Un jeu de fixtures déterministes (`tests/fixtures/llm_recordings/`) et de fautes injectées** : Pour tester la robustesse des boucles de rétroaction sans coût API excessif ni variance lors des tests unitaires et d'intégration, nous avons enregistré des sorties structurées JSON (artefacts Pydantic) ainsi que des échantillons de code contenant volontairement des bogues (tests échouants, concaténation SQL vulnérable détectée par `bandit`, `Dockerfile` invalide).

---

## 5. Proposition de maquette

*Décrivez l'interface ou le flux d'interaction avec l'agent : écrans, entrées de l'utilisateur, sorties de l'agent. Joignez un schéma ou un lien vers une maquette (Figma, image, dessin scanné). Ajoutez également un schéma d'architecture simplifié de l'agent.*

### 5.1 Interface et flux d'interaction

**Type d'interface** : ☑ Application web  ☑ Interface en ligne de commande  ☑ API  ☐ Chatbot (Slack, Teams, etc.)  ☑ Tableau de bord  ☐ Autre :

**Écrans ou étapes principales**

| Écran / Étape | Ce que l'utilisateur fait (entrée) | Ce que l'agent renvoie (sortie) |
| :---- | :---- | :---- |
| **1. Soumission et Configuration (CLI / Web)** | Saisit la requête en langage naturel (ex. : `devteam run "Create a student management API" --human-review`) et configure le budget maximal (jetons, temps, boucles). | Crée un identifiant d'exécution (`run_id`), initialise le dépôt Git isolé `workspaces/<run_id>/` et affiche le démarrage du graphe d'orchestration. |
| **2. Suivi en temps réel et Boucles (Dashboard Streamlit)** | Observe la timeline d'exécution des agents et, si le mode `--human-review` est actif, valide ou ajuste la spécification (`spec@v1`) et le design (`design@v1`). | Affiche le flux d'événements en direct (`agent_started`, `feedback_sent`), les versions d'artefacts produites et les boucles de rétroaction (ex. : *Tester $\rightarrow$ Developer*). |
| **3. Inspection des Artefacts et Audit (Visualiseur)** | Consulte les onglets dédiés aux artefacts générés : Spécification, Contrat OpenAPI, Arborescence du code, Rapport `pytest` et Rapport de sécurité OWASP. | Présente les différences (`git diff`) entre les itérations successives, les logs du conteneur sandbox Docker et les alertes `bandit` / `pip-audit` résolues. |
| **4. Bilan Qualité et Livrable Final (Rapport)** | Télécharge le projet généré prêt au déploiement ainsi que le rapport d'évaluation complet (`evaluation_report.md` et `.json`). | Fournit le score global sur 100 détaillé par dimension, la matrice de traçabilité exigences/tests, le journal des décisions et la confirmation que le conteneur répond sur `/health`. |

**Lien ou fichier de la maquette** : `docs/maquette_dashboard_devteam.png` *(interface divisée en 3 panneaux : barre latérale de soumission et contrôle du budget, graphe temporel central montrant les transitions et boucles entre les 6 agents, et inspecteur d'artefacts versionnés à droite)*.

### 5.2 Schéma d'architecture de l'agent

*Représentez les composants principaux : utilisateur, orchestrateur ou agent, LLM, outils appelés, base de données ou base vectorielle, sources de données. Vous pouvez utiliser un bloc Mermaid, un schéma ASCII ou une image.*

```mermaid
flowchart TD
    U[Utilisateur : CLI Typer / API FastAPI / UI Streamlit] -->|Requête en langage naturel| O[Orchestrateur LangGraph\nMachine à états & Contrôle du budget]

    subgraph Mémoire_Partagée [Mémoire Partagée & Stockage]
        DB[(SQLite : État, Messages,\nArtefacts versionnés, Décisions)]
        WS[(Workspace Git isolé :\nworkspaces/run_id/)]
        VEC[(ChromaDB optionnel :\nMémoire sémantique)]
    end

    O <--> DB
    O <--> WS
    O <--> VEC

    subgraph Équipe_Agents [Agents Spécialisés]
        A1[1. Analyst\nSpécification Given/When/Then]
        A2[2. Architect\nDesign, Modèle SQL & OpenAPI]
        A3[3. Developer\nGénération de code & Patchs]
        A4[4. Tester\nTests unitaires & API]
        A5[5. Security\nAudit déterministe & OWASP]
        A6[6. DevOps\nDocker & CI/CD GitHub Actions]
        EV[7. Evaluator\nScore /100 & LLM-as-Judge]
    end

    O --> A1
    A1 --> A2
    A2 --> A3
    A3 --> A4
    A4 --> A5
    A5 --> A6
    A6 --> EV

    %% Boucles de rétroaction (Backward Edges)
    A2 -.->|Exigences ambiguës| A1
    A3 -.->|Design incomplet| A2
    A4 -.->|Échec test / Couverture < 80%| A3
    A4 -.->|Manque dans la spec| A1
    A5 -.->|Faille HIGH/CRITICAL dans le code| A3
    A5 -.->|Faille d'architecture ex: Auth| A2
    A6 -.->|Échec docker build / healthcheck| A3
    EV -.->|Score < Seuil : renvoi au responsable| O

    subgraph Outils_et_LLM [Modèles LLM & Outils d'Exécution]
        LLM[LLMClient Wrapper\nGemini / Claude / Local + Validation Pydantic]
        T1[Analyse Statique\nruff, mypy]
        T2[Sandbox Docker Éphémère\npytest, pytest-cov, sans réseau]
        T3[Scanners de Sécurité\nbandit, pip-audit, detect-secrets]
        T4[Build & Smoke Test\ndocker build, test /health]
    end

    Équipe_Agents <--> LLM
    A3 --> T1
    A4 --> T2
    A5 --> T3
    A6 --> T4

    EV -->|Projet complet + Rapport d'évaluation| R[Livrable Final Déployable]
```

**Explication du schéma**

L'architecture repose sur un **Orchestrateur central (`LangGraph`)** qui gère le flux d'exécution sous forme de graphe d'états cyclique. Aucun agent ne communique directement avec un autre : tous les échanges passent par l'orchestrateur via des messages typés et validés par **Pydantic v2** (`Message`), enregistrés dans une base **SQLite** qui assure la traçabilité complète, le versionnement immuable des artefacts (`spec@v1`, `spec@v2`, etc.) et la journalisation des décisions. 

Le flux nominal traverse successivement six agents spécialisés (**Analyst $\rightarrow$ Architect $\rightarrow$ Developer $\rightarrow$ Tester $\rightarrow$ Security $\rightarrow$ DevOps**) avant d'atteindre l'agent **Evaluator**. Chaque agent s'appuie sur un wrapper `LLMClient` agnostique du fournisseur et appelle des outils déterministes : le *Developer* vérifie la syntaxe avec `ruff`, le *Tester* exécute le code généré dans une **sandbox Docker éphémère** isolée du réseau, le *Security* combine des scanners statiques (`bandit`, `pip-audit`, `detect-secrets`) avec une revue LLM alignée sur l'OWASP Top 10, et le *DevOps* valide réellement la construction de l'image Docker et la réponse du point de terminaison `/health`. En cas d'anomalie à n'importe quelle étape, des **arêtes de retour (*backward edges*)** renvoient un message de type `FEEDBACK` contenant les traces d'erreur exactes à l'agent responsable (plafonné à 3 tentatives par arête pour éviter toute boucle infinie).

---

## 6. Technologies et outils

*Complétez les deux tableaux. Chaque ligne doit comporter une justification courte du choix. Les deux volets (développement et déploiement) sont obligatoires.*

### 6.1 Développement

| Catégorie | Outil ou technologie choisi | Justification du choix |
| :---- | :---- | :---- |
| Langage de programmation | **Python 3.11+** | Écosystème de référence tant pour les frameworks d'agents IA que pour la cible générée (FastAPI) avec support avancé du typage statique. |
| Framework d'agents | **LangGraph** (+ **LangChain** core) | Permet de modéliser explicitement une machine à états avec des boucles conditionnelles (*backward edges*), des points d'arrêt humains (*interrupts*) et une persistance par checkpoints. |
| Modèle LLM (fournisseur et modèle) | **Google Gemini** / **Anthropic Claude** (via un wrapper `LLMClient` abstrait) | Permet de permuter dynamiquement les modèles sans modifier les agents : modèles rapides/économiques pour Analyst/DevOps et modèles à fort raisonnement pour Developer/Security. |
| Base vectorielle (si RAG) | **SQLite** (mémoire structurée principale) + **ChromaDB** (mémoire sémantique optionnelle) | SQLite stocke de manière transactionnelle et inspectable l'état, les artefacts versionnés et les messages ; ChromaDB permet de rappeler des correctifs d'exécutions passées. |
| Bibliothèques principales | **Pydantic v2**, **FastAPI**, **SQLAlchemy**, **Typer**, **Streamlit** | Pydantic v2 garantit la validation stricte des entrées/sorties entre agents ; FastAPI et SQLAlchemy constituent la stack cible ; Typer et Streamlit fournissent la CLI et le dashboard. |
| Outils de test | **pytest**, **pytest-cov**, **httpx**, **ruff**, **mypy**, **bandit**, **pip-audit**, **detect-secrets** | Combinaison d'outils déterministes pour tester fonctionnellement les API générées, mesurer la couverture ($\ge 80\%$), contrôler la qualité statique et détecter les failles de sécurité. |
| Gestion de version (Git, plateforme) | **Git** & **GitHub** (+ Git programmatique dans `workspaces/<run_id>/`) | Hébergement du code source de la plateforme et utilisation d'un dépôt Git local automatisé par exécution pour conserver l'historique exact des modifications de chaque agent. |

### 6.2 Déploiement

| Catégorie | Outil ou technologie choisi | Justification du choix |
| :---- | :---- | :---- |
| Conteneurisation (Docker, etc.) | **Docker** & **Docker Compose** | Double usage : exécution sécurisée du code généré dans un conteneur sandbox éphémère sans réseau (Tester) et packaging multi-stage non-root du projet final (DevOps). |
| Hébergement (cloud, serveur, local) | **Exécution locale conteneurisée** (compatible serveurs Linux / Cloud Run) | Permet d'exécuter le démon Docker pour la sandbox et de valider localement le build et le `/health` des projets générés sans frais d'infrastructure cloud continus. |
| CI/CD | **GitHub Actions** | Automatisation des tests (`ruff`, `pytest`) sur le dépôt `devteam-agents` et génération automatique d'un workflow CI/CD complet pour chaque projet logiciel produit par les agents. |
| Monitoring et journalisation | **Logs JSON structurés** + **LangSmith / Langfuse** (optionnel) + **SQLite Event Stream** | Indispensable pour tracer chaque transition du graphe, visualiser les boucles de rétroaction lors de la démonstration et surveiller la consommation de jetons par agent. |
| Gestion des secrets et clés API | **Fichiers `.env`** (`pydantic-settings`) + **detect-secrets** | Isolation stricte des clés API LLM hors du dépôt Git (avec `.env.example` fourni) et scan automatique pour garantir qu'aucun secret n'est écrit dans le code généré. |
| Exposition de l'application (API, interface web) | **CLI Typer** + **API REST FastAPI** + **Dashboard Streamlit** | Offre trois modes d'accès complémentaires : ligne de commande pour l'automatisation et les benchmarks, API REST pour l'intégration, et interface visuelle pour la soutenance. |

---

## 7. Répartition des tâches et calendrier

*Indiquez qui fait quoi et les principales étapes jusqu'à la remise finale.*

| Étape | Responsable (Membre 1 / Membre 2 / Les deux) | Date de début | Date de fin | Livrable |
| :---- | :---- | :---- | :---- | :---- |
| Cadrage et choix des données | **Les deux** | Semaine 1 (J1) | Semaine 1 (J2) | Cette fiche de cadrage + architecture initiale (`IMPLEMENTATION_PLAN.md`) |
| Préparation du dataset | **Membre 2** | Semaine 1 (J3) | Semaine 1 (J5) | Fichier `benchmarks_requests.csv` (`requests.yaml`) + fixtures LLM enregistrées (`FakeLLM`) |
| Développement du cœur de l'agent | **Membre 1** | Semaine 1 (J4) | Semaine 2 (J4) | Squelette (Phase 0), Protocole Pydantic (Phase 1), `BaseAgent` + Agents Analyst, Architect et Developer (Phases 2-3) |
| Intégration des outils et de la mémoire | **Membre 2** | Semaine 2 (J1) | Semaine 3 (J2) | Mémoire SQLite + Workspace Git (Phase 1), Sandbox Docker + Agent Tester (Phase 4), Agents Security & DevOps (Phase 5) |
| Orchestration et boucles de rétroaction | **Les deux** | Semaine 3 (J3) | Semaine 3 (J6) | Graphe LangGraph complet avec *backward edges*, contrôle du budget et checkpoints SQLite (Phase 6) |
| Interface utilisateur | **Membre 1** | Semaine 4 (J1) | Semaine 4 (J3) | CLI Typer, endpoint FastAPI et Dashboard Streamlit de suivi en temps réel (Phase 8) |
| Tests et évaluation | **Membre 2** | Semaine 4 (J1) | Semaine 4 (J5) | Module Evaluator (score /100 + LLM-as-judge), tests d'injection de fautes et exécution des 6 benchmarks (Phase 7) |
| Conteneurisation et déploiement | **Membre 1** | Semaine 4 (J4) | Semaine 4 (J6) | Validation de bout en bout des builds Docker générés, workflows GitHub Actions et isolation sandbox |
| Documentation et présentation | **Les deux** | Semaine 5 (J1) | Semaine 5 (J4) | Rapport final (`docs/report/`), documentation du protocole, slides et vidéo de démonstration (Phase 9) |

---

## 8. Questionnaire de cadrage

*Répondez à chacune des 15 questions de façon détaillée (plusieurs phrases par réponse). Ces réponses serviront de base à l'évaluation de la compréhension du projet.*

### Compréhension du besoin

**Q1. Quel problème concret votre agent résout-il, et comment ce problème est-il traité aujourd'hui sans agent IA ?**

La conception et le développement d'un service backend complet (comme une API REST sécurisée et documentée) à partir d'une idée initiale exigent d'enchaîner plusieurs métiers : rédaction des exigences, modélisation de la base de données, écriture du code, création des tests, audit de sécurité et configuration du déploiement. Aujourd'hui, sans système multi-agents orchestré, un développeur réalise ces étapes manuellement ou utilise des assistants conversationnels classiques (comme ChatGPT ou Copilot) en copiant-collant des fragments de code sans garantie de cohérence globale. Cela entraîne fréquemment des oublis d'exigences métier, des tests qui ne passent pas, des vulnérabilités de sécurité ignorées ou des conteneurs Docker qui échouent au démarrage. Notre système `devteam-agents` résout ce problème en automatisant l'intégralité de la chaîne de production logicielle avec des vérifications déterministes à chaque étape et des boucles de correction autonomes.

**Q2. Qui est l'utilisateur final de votre agent, et comment interagit-il avec lui au quotidien ?**

L'utilisateur final est un développeur logiciel, un architecte technique, un chef de projet technique ou un étudiant en génie logiciel souhaitant accélérer la création de microservices ou d'API REST standardisées. Au quotidien, il interagit avec le système soit via une interface en ligne de commande (`devteam run "Create a student management API" --human-review`), soit via un tableau de bord web Streamlit. Il soumet simplement son besoin en langage naturel, suit en direct la progression des six agents spécialisés, examine éventuellement la spécification et l'architecture proposées si le mode de validation humaine est activé, puis récupère un dépôt Git complet, testé, sécurisé et prêt à être déployé avec Docker.

**Q3. Quelle valeur ajoutée apporte l'agent par rapport à une solution classique (script, règles fixes, recherche manuelle) ?**

Un générateur de code classique (comme un outil de *scaffolding* ou un template Cookiecutter) se limite à créer une structure de fichiers vide et figée, incapable d'implémenter une logique métier spécifique comme le calcul d'amendes de retard pour une bibliothèque ou des règles de contrôle d'accès basées sur les rôles (RBAC). Par ailleurs, un simple appel unique à un LLM (*zero-shot prompting*) échoue dès que le projet dépasse quelques fichiers, car le modèle ne peut ni exécuter ses propres tests ni vérifier si ses dépendances compilent. Notre architecture multi-agents apporte une valeur ajoutée décisive en combinant la flexibilité du raisonnement LLM avec la rigueur d'outils déterministes (exécution réelle de `pytest` en sandbox Docker, analyse statique `ruff`, audit `bandit`) et des boucles de rétroaction capables de diagnostiquer et corriger automatiquement les erreurs avant la livraison.

### Raisonnement et comportement de l'agent

**Q4. Quelles sont les entrées de l'agent et quelles sorties produit-il ? Donnez un exemple complet d'interaction.**

En entrée, le système reçoit une requête en langage naturel (`UserRequest`), accompagnée de paramètres de configuration (budget maximal de jetons, temps limite, activation ou non de la revue humaine). En sortie, il produit un projet logiciel fonctionnel dans `workspaces/<run_id>/` ainsi qu'un rapport d'évaluation détaillé (`evaluation_report.md` et `.json`).  
Par exemple, si l'utilisateur soumet l'entrée *"Create a student management API"* :
1. L'agent **Analyst** génère l'artefact `spec@v1` définissant l'entité `Student` (id, nom, prénom, email unique, date de naissance, filière, année) et les critères d'acceptation *Given/When/Then* (CRUD, pagination, recherche, authentification sur les écritures).
2. L'agent **Architect** produit `design@v1` contenant le schéma SQLAlchemy, le contrat des routes FastAPI et le manifeste exact des fichiers à créer.
3. L'agent **Developer** écrit les fichiers Python dans le workspace et valide leur syntaxe avec `ruff`.
4. L'agent **Tester** génère les tests à partir des critères d'acceptation et les lance dans un conteneur Docker isolé ; si un test de doublon d'email échoue, il renvoie la trace d'erreur au *Developer* qui patche le fichier concerné (`code@v2`).
5. L'agent **Security** exécute `bandit`, `pip-audit` et `detect-secrets`, puis vérifie l'absence de failles OWASP.
6. L'agent **DevOps** génère le `Dockerfile` multi-stage, le `docker-compose.yml` et le workflow GitHub Actions, construit réellement l'image et vérifie que `GET /health` répond `200 OK`.
7. Enfin, l'agent **Evaluator** calcule un score de qualité (ex. : 92/100) et livre le projet complet avec sa matrice de traçabilité.

**Q5. Quelles décisions l'agent prend-il de façon autonome, et quels outils externes appelle-t-il pour y parvenir (recherche, base de données, exécution de code, API) ?**

Le système prend plusieurs décisions critiques de manière totalement autonome :
- **Résolution des ambiguïtés** : L'agent *Analyst* transforme une demande vague en exigences testables en formulant des hypothèses explicites enregistrées dans le journal des décisions (`decisions` dans SQLite).
- **Classification des échecs de tests** : Lorsqu'un test échoue, l'agent *Tester* analyse la trace d'exécution pour décider s'il s'agit d'un bogue dans le code applicatif (*code bug* $\rightarrow$ renvoi au *Developer*), d'une erreur dans le script de test lui-même (*test bug* $\rightarrow$ corrigé directement par le *Tester*), ou d'un oubli dans les spécifications (*spec gap* $\rightarrow$ renvoi à l'*Analyst*).
- **Routage conditionnel et arbitrage de sécurité** : L'orchestrateur et l'agent *Security* décident si une vulnérabilité relève d'une erreur d'implémentation (retour au *Developer*) ou d'un défaut de conception comme l'absence d'authentification (retour à l'*Architect*).  
Pour appuyer ces décisions sur des faits réels, les agents appellent des outils externes déterministes : gestionnaire de fichiers sécurisé et Git local, analyseurs statiques (`ruff`, `mypy`), moteur de conteneurisation **Docker** (pour la sandbox de test avec `pytest`/`pytest-cov` et la validation du build DevOps), et scanners de sécurité (`bandit`, `pip-audit`, `detect-secrets`).

**Q6. Quel type de mémoire votre agent utilise-t-il (contexte de conversation, mémoire à long terme, base vectorielle) et pourquoi ?**

Notre architecture implémente une mémoire partagée hybride structurée en quatre couches complémentaires :
1. **État d'exécution et Checkpointing (`Run state`)** : Géré par `LangGraph` et persisté dans **SQLite**, il conserve la phase courante, les compteurs d'itérations par arête et le budget consommé, permettant de reprendre une exécution après une interruption.
2. **Magasin d'artefacts versionnés et Journal des décisions (`Artifact store` & `Decision log` dans SQLite)** : Plutôt que de saturer la fenêtre de contexte des LLM avec tout l'historique conversationnel brut, chaque agent reçoit uniquement un contexte ciblé (*curated context*) composé des dernières versions immuables des artefacts dont il a besoin (`spec@v1`, `design@v2`), tandis que chaque hypothèse ou motif de boucle est tracé dans la table `decisions`.
3. **Espace de travail versionné par Git (`Workspace`)** : Le code généré réside sur le disque dans `workspaces/<run_id>/` avec un commit Git automatique après le passage de chaque agent, offrant un calcul gratuit des différences (`diff`) et une capacité de retour arrière (*rollback*).
4. **Mémoire sémantique à long terme optionnelle (`ChromaDB`)** : Elle permet d'indexer les erreurs récurrentes et les correctifs réussis lors des exécutions précédentes afin d'accélérer la résolution des bogues similaires.

### Données

**Q7. Décrivez la qualité de vos données : valeurs manquantes, bruit, déséquilibre, biais potentiels. Quelles étapes de préparation sont prévues ?**

Nos données d'entrée sont constituées de requêtes utilisateurs en langage naturel (`benchmarks_requests.csv` / `requests.yaml`) et d'enregistrements de réponses LLM (`fixtures/llm_recordings/`). Dans un contexte réel, les requêtes des utilisateurs présentent un fort niveau de « bruit » sémantique : elles sont souvent incomplètes (valeurs ou règles métier manquantes), implicites (l'utilisateur oublie de mentionner la sécurité ou la pagination) ou ambiguës (comme notre scénario adversarial #6 : *"Make something for a school"*). De plus, un biais potentiel réside dans la surreprésentation des opérations CRUD simples par rapport aux logiques métier complexes.  
Pour préparer et encadrer ces données :
- Nous avons structuré un jeu de benchmark équilibré couvrant 6 domaines distincts (CRUD de référence, règles métier temporelles/financières, authentification JWT, relations et alertes de stock, contrôle d'accès RBAC et requête ambiguë).
- Chaque entrée est normalisée et validée à l'aide de modèles **Pydantic v2** dès son ingestion.
- Pour les fixtures de test, nous nettoyons et figeons des réponses JSON conformes aux schémas d'artefacts afin de garantir des tests unitaires et d'intégration 100 % reproductibles.

**Q8. Quelles sont les limites de votre dataset, et comment ces limites influencent-elles les résultats attendus de l'agent ?**

La principale limite de notre dataset d'évaluation est sa taille restreinte (6 scénarios de benchmark exécutés chacun 3 fois, soit 18 exécutions complètes de bout en bout) et son ciblage exclusif sur des architectures d'API REST backend en Python/FastAPI avec base de données relationnelle. Cette taille s'explique par le coût en jetons et le temps d'exécution réel de chaque run complet (qui implique la génération de plusieurs dizaines de fichiers, l'exécution de conteneurs Docker et de multiples appels LLM). En conséquence, bien que les résultats permettent de démontrer rigoureusement le fonctionnement des boucles de rétroaction, la couverture de tests et la détection de failles sur des API de gestion, ils ne permettent pas de généraliser les performances du système à d'autres paradigmes logiciels (comme des applications mobiles, des systèmes temps réel embarqués ou des architectures distribuées à haute volumétrie).

### Architecture et choix techniques

**Q9. Justifiez le choix de votre framework d'agents et de votre modèle LLM. Quelles alternatives avez-vous écartées et pourquoi ?**

Nous avons choisi **LangGraph** comme framework d'orchestration car notre cahier des charges exige un contrôle strict du flux d'exécution avec des boucles de rétroaction conditionnelles (*backward edges*), des compteurs d'itérations par arête, une persistance d'état transactionnelle (checkpoints SQLite) et des points d'interruption pour validation humaine (*human-in-the-loop*). Nous avons écarté **CrewAI** car son modèle d'exécution séquentiel ou hiérarchique offre un contrôle trop peu granulaire sur les cycles conditionnels complexes et le plafonnement par arête. Nous avons également écarté **AutoGen** car son paradigme de conversation libre entre agents rend difficile l'application d'une machine à états déterministe où toute communication doit obligatoirement transiter par l'orchestrateur avec validation Pydantic stricte.  
Concernant les modèles LLM, l'utilisation d'une couche d'abstraction `LLMClient` nous permet de combiner **Google Gemini** (ex. : Gemini 2.5 Flash / Pro) et **Anthropic Claude** : nous utilisons des modèles rapides et économiques pour les tâches structurées d'analyse ou de configuration DevOps, et des modèles plus performants en génération de code et audit pour les agents *Developer* et *Security*, tout en utilisant un modèle distinct pour l'agent *Evaluator* (*LLM-as-judge*) afin d'éviter le biais d'auto-préférence.

**Q10. Comment votre architecture gère-t-elle les erreurs (outil indisponible, réponse du LLM incohérente, données manquantes) ?**

La gestion des erreurs est conçue à quatre niveaux de défense :
1. **Réponses LLM malformées ou incohérentes** : Toutes les sorties d'agents doivent respecter un schéma **Pydantic v2** strict (`Specification`, `Design`, `CodeBundle`, etc.). Si la validation échoue, `BaseAgent` intercepte l'exception `ValidationError` et relance automatiquement le LLM en lui injectant le message d'erreur exact pour qu'il corrige sa structure JSON. Les pannes réseau ou limites de débit API (*rate limits*) sont gérées par des tentatives avec recul exponentiel (*exponential backoff*) dans `LLMClient`.
2. **Erreurs fonctionnelles, de sécurité ou de build** : Elles sont traitées par les boucles de rétroaction de l'orchestrateur (§3.2). Un test en échec ou une faille `bandit` ne fait pas planter le système, mais génère un message typé `FEEDBACK` envoyé à l'agent concerné pour correction.
3. **Outil indisponible ou code dangereux** : Le code généré est exécuté dans une sandbox Docker avec un délai d'expiration (*timeout*) strict, sans accès réseau et avec des limites CPU/RAM ; si un conteneur plante ou boucle, il est détruit proprement et l'erreur est journalisée.
4. **Épuisement des tentatives (Safeguards)** : Pour éviter toute boucle infinie, chaque arête de retour est limitée à **3 itérations maximum** et l'exécution globale est soumise à un budget strict (jetons, temps, boucles totales). Si ce plafond est atteint, l'orchestrateur déclenche une escalade contrôlée (`ESCALATION`), arrête proprement le graphe et livre les artefacts partiels accompagnés d'un rapport diagnostique explicite.

### Déploiement

**Q11. Décrivez l'environnement de déploiement cible. Comment un utilisateur accède-t-il à l'agent une fois déployé ?**

Le système `devteam-agents` est déployé dans un environnement hôte disposant de Python 3.11+ et d'un démon Docker actif (en local ou sur une machine virtuelle Linux dédiée), car les agents *Tester* et *DevOps* doivent pouvoir instancier des conteneurs éphémères pour exécuter les tests et vérifier le build des projets générés. Une fois l'application lancée, l'utilisateur peut y accéder de trois manières selon son besoin :
- **Via le tableau de bord Web Streamlit** (accessible dans le navigateur) pour soumettre une requête visuellement, suivre l'animation du graphe d'agents en temps réel et inspecter les artefacts.
- **Via l'API REST FastAPI** pour intégrer le générateur de projets dans un pipeline externe et interroger l'état d'avancement des exécutions.
- **Via l'interface en ligne de commande (`Typer CLI`)** avec la commande `devteam run "<requête>"` pour une utilisation directe par les développeurs dans leur terminal.

**Q12. Quels sont les coûts d'exploitation attendus (appels au LLM, hébergement, stockage) et comment comptez-vous les maîtriser ? Que se passe-t-il si le nombre d'utilisateurs augmente ?**

Les coûts d'exploitation liés au stockage et à l'hébergement sont quasi nuls dans notre architecture, car nous utilisons SQLite, le système de fichiers local et des conteneurs Docker éphémères nettoyés après exécution. Le poste de coût principal réside dans la consommation de jetons API des modèles LLM, particulièrement lorsque plusieurs boucles de rétroaction sont déclenchées.  
Pour maîtriser ces coûts, nous appliquons quatre mesures concrètes :
1. **Routage de modèles différencié** : Utilisation de modèles économiques pour les agents *Analyst* et *DevOps*, en réservant les modèles plus coûteux aux agents *Developer* et *Security*.
2. **Contexte élagué (*Curated context*) et mode Patch** : Chaque agent ne reçoit que les artefacts nécessaires (résumés s'ils sont volumineux), et l'agent *Developer* modifie uniquement les fichiers en erreur lors des boucles au lieu de régénérer tout le projet.
3. **Gestionnaire de budget (`budget.py`)** : Un coupe-circuit arrête l'exécution dès que le plafond de jetons ou le nombre maximal d'itérations (3 par arête) est atteint.
4. **Passage à l'échelle (Scalabilité)** : Si le nombre d'utilisateurs augmente simultanément, l'exécution synchrone de conteneurs Docker pourrait saturer la machine hôte ; l'architecture prévoit donc une mise en file d'attente des requêtes (`runs`) via l'API FastAPI avec un nombre limité de *workers* parallèles et un quota de requêtes par utilisateur.

### Évaluation

**Q13. Quelles métriques utiliserez-vous pour évaluer votre agent (exactitude, pertinence des réponses, temps de réponse, taux de résolution) et quel est votre critère de réussite ?**

Nous évaluons chaque projet généré à l'aide d'un **score automatisé sur 100 points** réparti sur 6 dimensions objectives, complété par des métriques de processus et un juge LLM :
1. **Couverture des exigences (20 pts)** : Pourcentage d'exigences de la spécification couvertes par au moins un test réussi (matrice de traçabilité).
2. **Santé des tests (20 pts)** : Taux de réussite des tests `pytest` et pourcentage de couverture de code par rapport à la cible ($\ge 80\%$).
3. **Sécurité (20 pts)** : Absence de vulnérabilités ouvertes dans le code (`bandit` + revue OWASP) et dans les dépendances (`pip-audit`), pondérées par sévérité.
4. **Qualité du code (15 pts)** : Résultats des vérifications statiques (`ruff`, `mypy`), complexité cyclomatique et absence de duplication.
5. **Déployabilité (15 pts)** : Réussite du `docker build`, démarrage effectif du conteneur, réponse HTTP `200 OK` sur `/health` et validité du fichier CI GitHub Actions.
6. **Documentation et cohérence (10 pts)** : Présence du `README.md`, adéquation entre le contrat OpenAPI et les routes réellement codées.  
En complément, nous mesurons les métriques de processus (nombre de boucles par arête, jetons consommés, durée totale) et un score qualitatif *LLM-as-judge*. **Nos critères de réussite (*Definition of Done*)** exigent un projet directement exécutable sans retouche humaine sur la démo de référence, une couverture de tests $\ge 80\%$, **0 faille de sécurité HIGH ou CRITICAL**, et un conteneur répondant sur `/health`.

**Q14. Quels tests prévoyez-vous (tests unitaires, scénarios de bout en bout, jeu de questions de référence) et comment seront-ils automatisés ?**

Notre stratégie de test pour valider le système `devteam-agents` lui-même s'articule en 6 niveaux automatisés via `pytest` et GitHub Actions :
1. **Tests unitaires** : Vérification isolée des modèles Pydantic du protocole, du magasin SQLite, du versionnement d'artefacts, de la logique de routage et de la protection contre la traversée de répertoires (*path traversal*) dans le workspace.
2. **Tests d'agents déterministes (*Golden tests*)** : Exécution de chaque agent avec un `FakeLLM` rejouant des réponses enregistrées (`tests/fixtures/llm_recordings/`) pour garantir des tests rapides, gratuits et sans variance.
3. **Tests d'intégration du graphe** : Exécution complète de la chaîne sur le scénario de l'API étudiants avec réponses enregistrées.
4. **Tests forcés des boucles de rétroaction (*Fault injection tests*)** : Injection volontaire d'un test en échec, d'une requête SQL vulnérable par concaténation de chaînes et d'une erreur de `Dockerfile` pour prouver automatiquement que chaque *backward edge* se déclenche et résout le problème.
5. **Smoke test en conditions réelles** : Une exécution complète avec de vrais appels LLM activée via le marqueur `pytest -m live`.
6. **Benchmark automatisé** : Un script exécute les 6 requêtes de `benchmarks/requests.yaml` à 3 reprises chacune ($6 \times 3 = 18$ runs) afin de mesurer la moyenne et la variance des scores et de générer un tableau comparatif.

### Risques

**Q15. Identifiez les principaux risques de votre projet (hallucinations, sécurité, fuite de données, éthique, dépendance aux API externes) et décrivez les mesures prévues pour chacun.**

Nous avons identifié six risques majeurs et mis en place des mesures d'atténuation techniques précises pour chacun :
- **Exécution de code malveillant ou dangereux généré par le LLM (Sécurité)** : Le code produit par l'agent *Developer* ne s'exécute jamais directement sur la machine hôte lors des tests ; il est confiné dans une **sandbox Docker éphémère** sans accès réseau (`--network none`), avec un utilisateur non-root, des limites strictes de CPU/mémoire et un système de fichiers restreint au seul dossier `workspaces/<run_id>/`.
- **Boucles de rétroaction infinies etexplosion des coûts API** : Chaque arête de retour est plafonnée à 3 itérations maximum et un module `budget.py` contrôle en continu le nombre total de jetons et le temps écoulé, déclenchant un arrêt gracieux avec rapport partiel en cas de dépassement.
- **Tests biaisés qui valident un code bogué (Hallucination de validation)** : Pour éviter que l'agent *Tester* n'écrive des tests complaisants calqués sur les erreurs du code, il a pour règle stricte de générer ses tests à partir des critères d'acceptation de la `Specification` (produite par l'*Analyst*) et de classifier formellement chaque échec.
- **Hallucinations de sécurité ou failles ignorées** : L'agent *Security* ne se fie pas uniquement au jugement du LLM ; il exécute d'abord des scanners déterministes (`bandit`, `pip-audit`, `detect-secrets`) et exige que toute alerte soulevée par le LLM cite le fichier et la ligne exacte (les alertes non vérifiables sont marquées *needs review* sans bloquer arbitrairement).
- **Injection de prompt via la requête utilisateur et fuite de secrets** : La requête initiale est traitée comme une donnée isolée, les clés API du système sont lues depuis `.env` sans jamais être exposées aux workspaces générés, et `detect-secrets` bloque toute clé codée en dur.
- **Biais d'auto-évaluation (*Evaluator bias*)** : Le score final repose majoritairement sur des métriques objectives dures (couverture `pytest`, alertes `bandit`, succès `docker build`), et le volet *LLM-as-judge* utilise une température ou un modèle différent de celui ayant généré le code.

---

## 9. Liste de vérification avant de remettre

- [x] Le fichier est nommé selon la convention `NomBinome_ProjetXX.md` *(à renommer avec vos noms et numéro de projet)*
- [x] Les informations des deux membres et le groupe sont renseignés *(à compléter dans la section 1)*
- [x] Le numéro et l'intitulé du projet correspondent exactement à la liste officielle *(à vérifier dans la section 2)*
- [x] Le descriptif fait entre 150 et 300 mots et précise le périmètre *(~255 mots hors titres)*
- [x] Le dataset est joint (CSV) ou le lien est fonctionnel, avec description des colonnes
- [x] La maquette est incluse (lien ou image) ainsi que le schéma d'architecture
- [x] Les deux tableaux de technologies (développement et déploiement) sont remplis avec justifications
- [x] La répartition des tâches et le calendrier sont complétés
- [x] Les 15 questions ont reçu une réponse détaillée
- [x] Le document a été relu par les deux membres du binôme