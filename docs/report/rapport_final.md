# devteam — Système multi-agents de développement logiciel

**Rapport final** — Module *Développement d'applications intelligentes*
Binôme : Matat · El Kharrat — Novembre 2026

> Les passages marqués **✍️ À compléter** sont à rédiger par le binôme. Tous les chiffres
> du rapport viennent d'exécutions réelles du système, référencées en annexe. La section 6.4
> (benchmark) se remplit automatiquement avec `python scripts/update_report.py` après un
> run de benchmark avec un vrai LLM.

---

## 1. Contexte et objectif

À partir d'une **seule demande en langage naturel** (par exemple *« Créer une API de gestion
des étudiants »*), une équipe d'agents spécialisés, coordonnée par un orchestrateur, doit
produire un projet logiciel **complet, testé, audité et déployable**, sans modification
humaine.

✍️ À compléter : motivation, enjeux (productivité, qualité du code généré par LLM, sécurité),
périmètre retenu (API REST Python/FastAPI) et ce qui est hors périmètre.

## 2. État de l'art

✍️ À compléter (1 à 2 pages), par exemple :
- Systèmes multi-agents pour le génie logiciel : ChatDev, MetaGPT, AgentVerse (rôles, communication).
- Agents de code : SWE-agent, OpenHands (exécution d'outils, boucle de correction).
- Évaluation : HumanEval / SWE-bench (correction fonctionnelle), **BaxBench** (correction **et** sécurité des backends, ETH Zurich, arXiv:2502.11844), LLM-as-a-judge et ses biais.
- Positionnement : ce que `devteam` apporte (boucles de retour bornées, preuves exigées, exécution réelle en sandbox, évaluation par métriques objectives).

## 3. Architecture

![Architecture du système](img/architecture.svg)

*Figure 1 — Architecture : interfaces, orchestrateur LangGraph, six agents, outils et mémoire partagée. En orange : les 7 arêtes de retour.*

| Agent | Entrée | Sortie | Outils |
|---|---|---|---|
| Analyst | demande | `Specification` (exigences `FR-NNN` en Given/When/Then, hypothèses) | LLM |
| Architect | spécification | `Design` (couches, manifeste de fichiers, modèle de données, contrat d'API, dépendances figées, ADR) | LLM |
| Developer | design | code + `CodeBundle` | LLM, ruff, vérificateur d'imports (AST), git |
| Tester | spécification + code | `TestReport` (couverture, échecs classés) | LLM, **sandbox Docker sans réseau**, pytest-cov |
| Security | code | `SecurityReport` (CWE, OWASP, verdict) | bandit, detect-secrets, pip-audit, LLM |
| DevOps | code | `DeploymentPackage` | LLM, **`docker build` réel + `GET /health`** |
| Evaluator | tous les artefacts | `EvaluationReport` (score /100) | ruff, AST, juge LLM |

**Principes clés** (détails : `docs/architecture.md`, `docs/protocol.md`) :
- **Communication typée** : tout échange est un modèle Pydantic strict ; une sortie LLM invalide est rejetée et redemandée avec l'erreur.
- **Pas de communication directe** entre agents : tout passe par l'orchestrateur (règle vérifiée par le modèle `Message` lui-même).
- **Mémoire append-only versionnée** : `specification@v1 → @v2`… ; chaque étape est aussi un commit git dans le workspace du run.
- **Boucles de retour bornées** : 3 itérations par arête, 10 au total, budget de tokens et de temps, puis arrêt propre (`partial`).
- **Preuves obligatoires** : un feedback contient ce qui a échoué, la preuve et le changement attendu ; une faille signalée par le LLM sans fichier/ligne valides ne bloque pas.

## 4. L'application

### 4.1 Exécution en ligne de commande

![Run complet dans le CLI](img/cli_run.svg)

*Figure 2 — `devteam` en ligne de commande : les six agents s'enchaînent, puis l'évaluation (run de rejeu, 36 s).*

![Run avec boucle de retour](img/cli_run_loop.svg)

*Figure 3 — Même demande avec un bug injecté : le Tester détecte 2 échecs, l'orchestrateur renvoie au Developer (`TESTER ➔ DEVELOPER (iteration 1)`), qui corrige ; le Tester relance et tout passe.*

### 4.2 Tableau de bord (Streamlit)

![Timeline des agents](img/dashboard_timeline.png)

*Figure 4 — Timeline : état de chaque agent et trace chronologique du run (artefacts versionnés, décisions, messages). On y voit `test_report@v1` (20/22), le feedback, `code_bundle@v2` (patch) puis `test_report@v2` (22/22).*

![Boucles de retour](img/dashboard_loops.png)

*Figure 5 — Boucles de retour : arête `tester->developer`, itération 1, avec la preuve transmise (`assert 400 == 409` sur le test de FR-006).*

![Code généré](img/dashboard_code.png)

*Figure 6 — Code généré par le Developer (routeur FastAPI), lu depuis le workspace git du run.*

![Rapport de sécurité](img/dashboard_security.png)

*Figure 7 — Rapport de sécurité : verdict, faille de durcissement (CWE-770 / API4:2023, fichier et ligne cités) et CVE réelle trouvée par pip-audit sur une dépendance.*

![Évaluation](img/dashboard_evaluation.png)

*Figure 8 — Score qualité /100 et détail des six dimensions.*

![Journal des décisions](img/dashboard_decisions.png)

*Figure 9 — Journal des décisions : hypothèses de l'Analyst, ADR de l'Architect, verdicts de chaque agent.*

### 4.3 API REST

![API REST](img/api_docs.png)

*Figure 10 — API REST (FastAPI) pour soumettre un run, suivre ses événements, consulter les artefacts et valider une revue humaine.*

## 5. Méthodologie d'évaluation

### 5.1 Score de qualité /100 (métriques objectives uniquement)

| Dimension | Poids | Mesure |
|---|---|---|
| Couverture des exigences | 20 | % d'exigences fonctionnelles avec au moins un test **qui passe** (matrice de traçabilité) |
| Santé des tests | 20 | ½ taux de réussite + ½ couverture rapportée à l'objectif (80 %) |
| Qualité du code | 15 | densité de remarques ruff (5 pts par remarque / 100 lignes) ; code non exécutable plafonné à 40 |
| Sécurité | 20 | 100 − pénalités par faille ouverte (critique 40, haute 25, moyenne 10, basse 3), CVE, secrets |
| Déployabilité | 15 | build Docker 40 + conteneur sain (`/health` 200) 40 + CI valide 20 |
| Documentation & cohérence | 10 | README 30 + contrat d'API ↔ **routes réellement présentes dans le code** 50 + fichiers du manifeste 20 |

Le **juge LLM** (grille fixe, 4 critères notés de 1 à 5 avec justification) est rapporté **à
part** et n'entre pas dans le score, pour limiter l'effet des biais connus (auto-préférence,
verbosité). Le rapport signale si le juge et les agents utilisent le même modèle.

### 5.2 Données

| Jeu | Contenu | Rôle |
|---|---|---|
| `benchmarks/requests.yaml` | 6 demandes métier (dont 1 volontairement ambiguë) | démo de référence, cas ambigus |
| BaxBench (ETH Zurich / LogicStar, MIT) | 28 scénarios `Python-FastAPI`, 58 endpoints, CWE attendus | vérité terrain contrat + sécurité |
| AutoBaxBench | 40 scénarios `Python-FastAPI`, 130 endpoints | extension |

Corpus total : **74 cas** (`data/README.md`).

## 6. Résultats

### 6.1 Tests du système

| Mesure | Résultat |
|---|---|
| Tests automatisés | **431 réussis**, 1 ignoré (symlinks sous Windows), 4 tests `live` (réseau/Docker) exécutés séparément |
| Qualité du code du système | ruff : 0 remarque ; mypy strict : 9 erreurs restantes, toutes liées au typage de LangGraph |
| Taille | ≈ 9 700 lignes de code source, ≈ 6 500 lignes de tests |

### 6.2 Exécution de bout en bout (rejeu)

Faute de clé d'API LLM au moment de la rédaction, le système complet a été exécuté en
**mode rejeu** (`scripts/replay_demo.py`) : l'orchestrateur, les six agents, la sandbox
Docker, les scanners de sécurité, le `docker build` et l'évaluateur sont **réels** ; seules
les réponses du LLM sont rejouées depuis des enregistrements. Ce mode valide la mécanique du
système, **pas** la qualité d'un LLM.

| Run | Boucles | Durée | Score | Statut |
|---|---|---|---|---|
| Demande « students API » | 0 | 36 s | **98,4 / 100** | completed |
| Même demande, bug injecté (400 au lieu de 409) | 1 (`tester->developer`) | 43 s | **98,4 / 100** | completed |

Détail (identique pour les deux runs une fois la boucle résolue) :

| Dimension | Score | Mesure réelle |
|---|---|---|
| Couverture des exigences | 100 | 7/7 exigences avec un test qui passe |
| Santé des tests | 100 | 22/22 tests passés dans la sandbox, couverture 94 % |
| Qualité du code | 100 | 0 remarque ruff sur 260 lignes |
| Sécurité | 92 | 1 point de durcissement (CWE-770, pas de limitation de débit) ; 1 CVE réelle : `python-dotenv==1.0.1` (PYSEC-2026-2270, corrigée en 1.2.2) |
| Déployabilité | 100 | `docker build` OK, `GET /health` → 200, CI valide |
| Documentation & cohérence | 100 | contrat ↔ routes 100 %, 17/17 fichiers du manifeste |

**Ce que montre le run avec boucle** : le Tester a classé les 2 échecs en `code_bug`,
l'orchestrateur a transmis la preuve au Developer, qui a corrigé **un seul fichier** par un
remplacement ciblé (`code_bundle@v2`, mode patch), puis le Tester a relancé : 22/22.

### 6.3 Critères d'acceptation

| Critère (plan) | Résultat |
|---|---|
| Projet exécutable sans modification humaine (démo de référence) | ✅ en rejeu ; ⏳ à confirmer avec un vrai LLM |
| Tests qui passent, couverture ≥ 80 % | ✅ 22/22, 94 % |
| Aucune faille HIGH/CRITICAL non résolue | ✅ verdict `pass` ; faille injectée (SQL par concaténation) détectée et bloquante : CWE-89, A03:2021, `app/db.py:9` |
| Image Docker construite, `/health` répond | ✅ (premier build 41 min sur cette machine, ~30 s ensuite grâce au cache) |
| Boucles de retour fonctionnelles | ✅ démontrée (figures 3 et 5) + 7 arêtes couvertes par les tests d'intégration |
| Score qualité avec détail | ✅ |
| Benchmark sur ≥ 5 demandes | ⏳ voir 6.4 |

### 6.4 Benchmark

<!-- BENCHMARK:START -->
⏳ **Non exécuté à la date de rédaction** : il nécessite une clé d'API LLM. Commande :

```
python scripts/run_benchmark.py              # 6 demandes x 3 exécutions
python scripts/update_report.py              # insère ici le tableau du dernier benchmark
```
<!-- BENCHMARK:END -->

### 6.5 Bugs trouvés grâce aux exécutions réelles

Tous les tests unitaires passaient, mais l'exécution réelle (Docker, interface) a révélé des
défauts que les simulations ne pouvaient pas voir. Chacun a été corrigé et couvert par un
test de non-régression :

| Composant | Symptôme | Cause | Correction |
|---|---|---|---|
| Sandbox de test | couverture lue à 0 % alors que 22/22 tests passaient → boucle inutile | l'utilisateur non-root ne pouvait pas écrire `.coverage` dans `/app` | `COVERAGE_FILE=/tmp/.coverage` |
| Developer (patch) | tout patch correct rejeté | les tests du Tester importent `pytest`, non déclaré → `DEP001` | le Developer ne contrôle que le code applicatif |
| Security | CVE comptée deux fois | pip-audit répète certains identifiants | dédoublonnage |
| Security | injection SQL notée MEDIUM, mot de passe en dur LOW (non bloquants) | sous-évaluation de bandit | escalade en HIGH des règles directement exploitables |
| Évaluation | code FastAPI propre pénalisé de 27 points | règles ruff inadaptées (`Depends(...)`, longueur 88) | règles alignées sur l'idiome FastAPI et le projet |
| Dashboard / CLI | onglets en erreur ou vides, boucle affichée `UNKNOWN ➔ UNKNOWN` | noms de champs absents du protocole | alignement sur les modèles réels |

## 7. Limites

- **Pas encore de benchmark avec un vrai LLM** : les résultats de la section 6.2 valident la mécanique, pas la capacité d'un modèle à produire ce code.
- **Cible unique** : API REST Python/FastAPI ; les dépendances figées imposent Python 3.11 pour le projet généré.
- **Métriques** : la duplication de code et mypy ne sont pas mesurés ; les préfixes ajoutés via `include_router(prefix=...)` ne sont pas résolus dans la comparaison contrat ↔ routes.
- **pip-audit** ne fournit pas de sévérité : les CVE sont comptées en MEDIUM (non bloquantes).
- **Coût** : un premier `docker build` peut être très long (téléchargements) ; le juge LLM ajoute des appels.
- ✍️ À compléter : limites observées lors du benchmark réel (demandes ambiguës, coût en tokens, variance entre exécutions).

## 8. Conclusion et perspectives

✍️ À compléter. Pistes déjà identifiées :
- brancher la recommandation de l'évaluateur (`recommend_route`) comme arête de retour dans le graphe ;
- exécuter Tester et Security en parallèle (fan-out / fan-in LangGraph) ;
- mémoire sémantique des corrections passées pour réduire le nombre de boucles ;
- autres piles cibles (Node/Express, Spring Boot) ;
- comparaison coût / qualité entre fournisseurs de LLM.

---

## Annexes

### A. Reproduire les résultats

```powershell
pip install -e ".[dev,ui]"
pytest                                   # tests du système
python scripts/replay_demo.py            # run complet rejoué (Docker requis)
python scripts/replay_demo.py --with-loop
python scripts/capture_screenshots.py    # figures du rapport (Edge + Playwright)
python scripts/run_benchmark.py          # benchmark avec un vrai LLM (.env)
python scripts/update_report.py          # insère le dernier benchmark dans ce rapport
```

### B. Runs cités

| Run | Fichier |
|---|---|
| Rejeu sans boucle — `4f024fe4-4a0b-46be-83cb-a07c5f030885` | `reports/runs/4f024fe4-…/evaluation_report.md` |
| Rejeu avec boucle — `2af0fc8d-e58e-4e7a-b4af-1d5630ce3f88` | `reports/runs/2af0fc8d-…/evaluation_report.md` |

Les dossiers `reports/` et `workspaces/` ne sont pas versionnés : ils se régénèrent avec les commandes ci-dessus.

### C. Documentation technique

- `docs/architecture.md` — architecture et décisions de conception par phase
- `docs/protocol.md` — protocole de communication entre agents
- `data/README.md` — jeux de données
