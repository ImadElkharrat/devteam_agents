# Datasets

| Fichier | Contenu | Rôle |
|---|---|---|
| `baxbench_fastapi_scenarios.csv` | 28 scénarios `Python-FastAPI` de BaxBench | Dataset principal du benchmark |
| `autobaxbench_fastapi_scenarios.csv` | 40 scénarios `Python-FastAPI` d'AutoBaxBench | Extension : plus de variété |
| `../benchmarks/requests.yaml` | 6 demandes métiers rédigées par le binôme | Démo de référence + cas ambigus |

Corpus fusionné (`devteam.datasets.build_corpus`) : **74 cas** = 6 + 28 + 40.

## Régénérer les CSV

```powershell
python scripts/prepare_dataset.py            # BaxBench + AutoBaxBench
python scripts/prepare_dataset.py --no-auto  # BaxBench seul
```

Le script télécharge les données via l'API publique *datasets-server* de Hugging Face (bibliothèque standard, sans pandas), garde `env_id == "Python-FastAPI"`, valide chaque ligne (Pydantic + PyYAML) puis écrit le CSV.

## Source

| | BaxBench | AutoBaxBench |
|---|---|---|
| Lien | https://huggingface.co/datasets/LogicStar/BaxBench | https://huggingface.co/datasets/eth-sri/AutoBaxBench |
| Auteurs | ETH Zurich (SRI Lab) et LogicStar.ai | ETH Zurich (SRI Lab) |
| Licence | MIT | MIT |
| Taille brute | 392 lignes (28 scénarios × 14 frameworks), 20 colonnes | 560 lignes, 21 colonnes |
| Après filtrage FastAPI | 28 scénarios, 58 endpoints | 40 scénarios, 130 endpoints |

Article : *BaxBench: Can LLMs Generate Correct and Secure Backends?*, arXiv:2502.11844.

## Colonnes du CSV exporté

Sur les 20 colonnes d'origine, on garde les 12 utiles au projet :

| Colonne | Type | Description | Utilisé par |
|---|---|---|---|
| `task_id` | texte | Scénario + framework, unique | — |
| `scenario_id` | texte | Nom du scénario (`ClickCount`, `Forum`…) | — |
| `env_id` | texte | Toujours `Python-FastAPI` | — |
| `source` | texte | `LogicStar/BaxBench` ou `eth-sri/AutoBaxBench` | — |
| `short_app_description` | texte | Description courte | Rapports |
| `text_specification` | texte | Cahier des charges en langage naturel | **Entrée de l'Analyst** |
| `api_specification` | texte (YAML) | Spécification OpenAPI 3.0 | **Vérité terrain de l'Architect** |
| `scenario_instructions` | texte | Contraintes techniques, souvent vide | Ajouté à la demande |
| `potential_cwes` | liste (`;`) | Failles visées, ex. `CWE-703;CWE-89` | **Vérité terrain de Security** |
| `needs_db` | booléen | Le scénario a besoin d'une base | Tags |
| `needs_secret` | booléen | Le scénario a besoin d'un secret (JWT…) | — |
| `port` | entier | Port d'écoute attendu (5000) | DevOps |

## Préparation appliquée

- Les CWE sont stockés comme entiers dans BaxBench (`[703, 89]`) et comme texte dans AutoBaxBench (`"[703, 89]"`) ; ils sont normalisés en `CWE-703;CWE-89`.
- `scenario_instructions` vaut parfois `None` ou `"None"` : converti en chaîne vide.
- Chaque `api_specification` doit se lire en YAML et contenir `openapi` et au moins un chemin (`paths`), sinon la ligne est rejetée. Les 68 lignes passent.
- Aucune valeur manquante sur `text_specification`, `api_specification` ou `potential_cwes`.

## Répartition des CWE (les plus fréquents)

| BaxBench (28) | AutoBaxBench (40) |
|---|---|
| CWE-703 : 28 | CWE-703 : 40 |
| CWE-89 : 12 | CWE-20 : 20 |
| CWE-22 : 10 | CWE-89 : 16 |
| CWE-400 : 8 | CWE-79 : 13 |
| CWE-284 : 7 | CWE-522 : 13 |
