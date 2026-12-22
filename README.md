# Contrôle des décomptes

Plateforme interne de contrôle mensuel des décomptes de marchés. La Direction marché crée le marché avec le bordereau de l’appel d’offres. Le Bureau d’ordre dépose et contrôle les pièces des marchés qui lui sont attribués, puis valide, demande une correction ou rejette le décompte. Le fichier original, son empreinte SHA-256, les versions, les corrections et les décisions restent consultables selon les habilitations.

## Démarrage local

Docker Desktop doit utiliser des conteneurs Linux x86-64. Docker Compose démarre le serveur web, le worker Python, le service documentaire `ai`, le microservice `invoice` et SQL Server 2022. L’interface est rendue par Jinja2. Le serveur Python accède à SQL Server via SQLAlchemy et Microsoft ODBC Driver 18. Le service `ai` exécute GLM-OCR avec Transformers et PyTorch. Le microservice `invoice` convertit les pages des factures et décomptes en images, les transmet à ce moteur partagé, puis extrait les données selon le type de pièce.

Copiez `.env.example` en `.env`. Renseignez `CONTROLE_APP_KEY` avec 32 octets aléatoires encodés en base64 et préfixés par `base64:`. Choisissez deux mots de passe SQL différents et complexes. `CONTROLE_DB_PASSWORD` accepte 16 à 128 caractères alphanumériques ou parmi `_@!#%+=.,-`. Les ports Web et SQL sont configurables dans le même fichier.

```sh
docker compose build web ai
docker compose run --rm --no-deps ai python -m app.glm_ocr
docker compose up -d --wait
docker compose ps --all
```

Ouvrez [l’application locale](http://localhost:8000). Les services `sql-init` et `migrate` doivent se terminer avec le code 0. Le worker lit les tâches persistantes de SQL Server et traite les décomptes et factures en arrière-plan. Les volumes Docker conservent la base SQL Server et les originaux privés après `docker compose down`. Le service documentaire est accessible sur le réseau Docker du projet.

### Accélérer GLM-OCR avec un GPU NVIDIA

Sur Windows, utilisez Docker Desktop avec le moteur WSL 2 et un pilote NVIDIA compatible CUDA 13.2. L’image PyTorch officielle fournit le runtime CUDA du conteneur. [Accès au GPU dans Docker Desktop](https://docs.docker.com/desktop/features/gpu/)

```sh
docker compose -f compose.yaml -f compose.gpu.yaml build ai
docker compose -f compose.yaml -f compose.gpu.yaml up -d --no-deps --wait ai
docker compose -f compose.yaml -f compose.gpu.yaml exec ai python -c "import torch; assert torch.cuda.is_available(); print(torch.cuda.get_device_name(0))"
```

Le fichier de configuration GPU assigne la carte NVIDIA au service documentaire et sélectionne le périphérique `cuda` pour GLM-OCR.

### GLM-OCR avec vLLM et MTP

Une fois le modèle installé et les services démarrés, attendez la fin des extractions en cours. Dans PowerShell, depuis le dossier qui contient `compose.yaml`, exécutez les commandes suivantes.

```powershell
.\ocr-gpu.ps1 -Mode mtp
docker compose -f compose.mtp.yaml ps
```

Le script prépare les images, libère la VRAM de l’ancien moteur, puis lance `ocr-mtp` dans un projet Compose séparé sur le réseau de l’application. Il vérifie la santé de vLLM et la lecture d’une image de test. En cas d’échec de démarrage ou d’inférence, il rétablit Transformers sur CUDA. L’API conserve ses routes et ses champs JSON. Les PDF restent dans les services locaux.

Le modèle [GLM-OCR](https://github.com/zai-org/GLM-OCR/blob/main/README.md) utilise trois jetons spéculatifs (`VLLM_MTP_TOKENS`), une fenêtre de 8 192 jetons et quatre séquences simultanées au maximum. Le script envoie les pages par deux. Il limite la fraction de VRAM à `VLLM_GPU_MEMORY_UTILIZATION` (0,85 par défaut) et la réduit si nécessaire pour garder 512 Mio libres d’après `nvidia-smi`. Ces valeurs se règlent avant le lancement. [Guide vLLM pour GLM-OCR](https://docs.vllm.ai/projects/recipes/en/stable/GLM/GLM-OCR.html)

La première activation télécharge l’image Docker et peut prendre plusieurs minutes. Après un redémarrage complet de Docker ou une recréation des services, relancez le script pour réactiver MTP. Pour consulter les journaux ou revenir au moteur CUDA classique, utilisez les commandes suivantes.

```powershell
docker compose -f compose.mtp.yaml logs --tail 60 ocr-mtp
.\ocr-gpu.ps1 -Mode transformers
```

### Mise à niveau d’une installation existante

Terminez les analyses en cours avant de redémarrer la pile. Conservez la clé `CONTROLE_APP_KEY` et les volumes `sqlserver-data` et `dossier-files`. La commande Python d’initialisation complète le schéma de manière additive. Les comptes, habilitations, marchés, versions, pièces privées et décisions existants sont repris. Après le démarrage du nouveau serveur, reconnectez-vous avec votre compte.

Les originaux Excel historiques sont téléchargeables. Le format Excel est accepté pour le retraitement des décomptes et des factures déjà déposés.

## Comptes et référentiel

La Direction marché arrive sur **Marchés** après connexion. Elle crée un marché depuis **Nouveau marché** avec son code, son intitulé, son client, son prestataire, son montant HT, sa date de début, son échéance et le bordereau Excel `.xlsx` de l’appel d’offres. Elle sélectionne un compte existant du Bureau d’ordre. La fiche permet aussi d’affecter un agent à un marché déjà enregistré.

Le classeur est limité à 20 Mio et 2 000 lignes de prestations. Les colonnes obligatoires sont **Code**, **Quantité** et **Prix unitaire (DH)**. Le libellé **Prix unitaire HT** est aussi accepté. Chaque code est unique. La désignation et l’unité sont facultatives. Une formule utilisée par un champ obligatoire doit avoir une valeur calculée enregistrée dans le classeur. Le marché et son bordereau sont créés ensemble après validation des lignes. La première version s’applique dès le démarrage du marché.

Le Bureau d’ordre arrive sur son tableau de bord de traitement. Il consulte les bordereaux des marchés qui lui sont affectés, dépose et vérifie leurs décomptes et factures, puis enregistre ses décisions. L’accès aux dossiers de décompte et au test d’extraction est réservé au Bureau d’ordre.

Sur une installation existante, les comptes portant un autre rôle restent dans la base pour conserver l’attribution des actions passées. Pour réactiver un de ces comptes, attribuez-lui son rôle métier via la commande `provision --replace`, avec les marchés auxquels il doit accéder.

Pour tester le circuit sur le bordereau fictif `M-001`, chargez le jeu de démonstration et provisionnez un compte par rôle. La commande demande le mot de passe de manière interactive.

```sh
docker compose exec web python -m app.cli demo
docker compose exec web python -m app.cli provision bureau@example.test bureau_ordre --name "Bureau d’ordre" --marche M-001
docker compose exec web python -m app.cli provision direction@example.test direction --name "Direction marché" --marche M-001
```

Pour charger un bordereau issu du référentiel source, fournissez un JSON UTF-8 à la commande `referentiel`. Les versions déjà importées sont conservées. Un nouveau dépôt sélectionne le bordereau applicable à sa période et conserve ce lien contractuel.

```sh
docker compose exec -T web python -m app.cli referentiel - < bordereau.json
```

Sous PowerShell, transmettez le fichier UTF-8 avec `Get-Content`.

```powershell
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Get-Content -LiteralPath bordereau.json -Raw -Encoding UTF8 | docker compose exec -T web python -m app.cli referentiel -
```

```json
{
  "reference": "M-001",
  "name": "Marché de démonstration",
  "number": 1,
  "effective_on": "2026-01-01",
  "lines": [
    {"code": "A102", "designation": "Prestation fictive", "unit": "m3", "quantity": "45.00", "unit_price": "250.00"}
  ]
}
```

Chaque utilisateur peut modifier son profil et son mot de passe, puis activer la double authentification avec une application compatible TOTP. Pour les e-mails de réinitialisation, renseignez `SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM`, les identifiants SMTP éventuels et `CONTROLE_PUBLIC_URL` dans `.env`. Activez `CONTROLE_COOKIE_SECURE=1` lorsque l’URL est servie en HTTPS.

## Contrôles de la version

Depuis **Décomptes**, le Bureau d’ordre sélectionne le marché, ajoute jusqu’à cinq décomptes et indique le mois associé à chaque fichier. Il peut joindre la facture au dépôt ou depuis le dossier modifiable. Le décompte et sa facture doivent être au format PDF. La validation exige une facture conforme pour chaque décompte. **Commencer le traitement** enregistre le lot et lance la file d’analyse. Le lot est limité à 100 Mio, factures comprises.

Dans le tableau détaillé, les blocages apparaissent en rouge, les alertes en ambre et les erreurs de code en violet, avec une explication sur la ligne concernée.

Le décompte doit porter les colonnes **Code**, **Unité**, **Quantité du marché**, **Quantité précédente**, **Quantité du mois**, **Quantité cumulée**, **Prix unitaire HT** et **Montant HT**. Une colonne Désignation peut les compléter. Les valeurs lues par OCR requièrent une revue humaine. Les fichiers sont limités à 20 Mio, les PDF à 50 pages et les décomptes à 2 000 lignes.

1. Pour chaque code, le moteur compare la quantité du marché et le prix unitaire HT déclarés à la quantité contractuelle et au prix unitaire HT de la version applicable du bordereau. Chaque écart déclenche un blocage avec les valeurs observée et attendue. Si un ancien bordereau ne fournit pas la quantité de référence, le moteur affiche une alerte à justifier.
2. La **quantité précédente** reprend le **cumul du même code** sur la période antérieure la plus proche du même marché. La version validée active a priorité. À défaut, le contrôle utilise provisoirement la dernière version non rejetée de cette période. Le premier décompte commence à zéro. Pour les suivants, un cumul manquant ou ambigu déclenche une alerte sans valeur attendue fictive. Une nouvelle prestation peut débuter à zéro si le décompte précédent contient d’autres codes. Les espaces autour du tiret et les variantes typographiques du tiret sont neutralisés pour comparer les codes. Le moteur compare le cumul déclaré à la quantité précédente plus celle du mois. Si ces deux quantités sont identiques, il passe directement au contrôle du montant HT, produit du cumul par le prix unitaire HT.
3. La fiche affiche la somme des montants HT des lignes et les totaux déclarés. Le moteur compare la somme au total du décompte et contrôle les sous-totaux identifiés sur chaque page. Si chaque ligne appartient à une page dotée d’un total déclaré, ces totaux peuvent fournir la base HT du décompte. Le Bureau d’ordre peut confirmer la lecture OCR ou déposer une nouvelle version du document. Pour une facture jointe, le moteur rapproche son HT de celui du décompte et contrôle **TTC = HT + TVA**. Lorsqu’un taux unique est disponible, il multiplie le HT par ce taux divisé par 100 et arrondit la TVA au centime.

Si un code apparaît plusieurs fois dans le décompte précédent, le contrôle du report (RM-04) utilise le prix unitaire HT exact lorsque le couple code et prix identifie une seule ligne dans chaque document. Sinon, le cumul reste à confirmer. Le contrôle des codes répétés (RM-02) reste actif.

Pour un dépôt groupé, indiquez un mois distinct par décompte successif. Deux dépôts du même mois sont des versions de la même période. Le worker traite deux documents en parallèle par défaut (`CONTROLE_WORKERS`, de 1 à 5). Il enregistre les lignes et les totaux de chaque PDF sous son propre identifiant. Les contrôles du même marché sont synchronisés par un verrou en base. Si DP2 termine avant DP1, son contrôle attend le cumul de DP1 et reprend automatiquement dès que celui-ci est disponible. En cas d’échec de lecture de DP1, relancez son extraction. Si seul le service de contrôle a échoué, **Relancer les contrôles** réutilise les valeurs enregistrées.

Le Bureau d’ordre valide les périodes dans l’ordre chronologique. Il peut supprimer un décompte de ses marchés affectés depuis la liste ou le dossier. La suppression retire les factures et traitements associés. Si un décompte validé servait de référence, les validations ultérieures actives du même marché sont rouvertes pour contrôle.

Les anomalies bloquantes, les écarts de calcul et les lectures incertaines doivent être résolus avant validation. La validation revérifie le décompte de référence dans une transaction. Elle refuse une validation rétroactive si une période ultérieure est déjà validée.

Les comparaisons des montants HT par ligne, des totaux HT et du rapprochement HT facture-décompte acceptent un écart absolu de 100 DH au maximum. Les quantités, prix unitaires HT, montants de TVA et TTC restent comparés exactement. Le moteur retient une précision de saisie maximale de six décimales. SQL Server Developer et le certificat local sont destinés au développement.

## Analyse assistée par un modèle local

Le service lit les bordereaux Excel avec openpyxl. Pour les décomptes et factures, pypdfium2 génère une image PNG en mémoire par page du PDF. GLM-OCR lit les tableaux et les textes à partir de ces images. En mode automatique, Tesseract et le texte intégré au PDF peuvent servir de secours. La plateforme conserve le PDF original pour consultation. [Fiche GLM-OCR de Z.ai](https://huggingface.co/zai-org/GLM-OCR)

La commande `python -m app.glm_ocr` télécharge les poids Safetensors officiels de `zai-org/GLM-OCR` dans le volume `glm-ocr-model`. Le téléchargement initial représente environ 2,65 Go. Une révision précise est fixée dans le code. Pendant l’analyse, Transformers lit les poids et exécute l’inférence dans le service local.

Pour réutiliser des poids déjà téléchargés sur la machine hôte, renseignez `GLM_OCR_HOST_MODEL_DIR` avec le chemin absolu de leur dossier dans `.env`. Pour une exécution directe en Python, installez `requirements.txt` et `requirements-ocr.txt` depuis `ai-service`. `GLM_OCR_MODEL_DIR` indique le dossier local des poids et `GLM_OCR_DEVICE` sélectionne `auto`, `cpu` ou `cuda` selon le PyTorch installé.

## Vérifications locales

### Simulation dans Jupyter

Démarrez les services avec `docker compose up -d --wait`, puis lancez `jupyter lab notebooks/01_bordereau.ipynb` depuis la racine du projet. Installez JupyterLab et ipywidgets avec `python -m pip install jupyterlab ipywidgets` si nécessaire.

Exécutez toutes les cellules du premier notebook. Avec le formulaire de dépôt, joignez le bordereau Excel, le décompte courant et la facture. Ajoutez le dernier décompte validé du même marché ou cochez **Premier décompte du marché** si le dossier ouvre le marché. Cliquez sur **Lancer les trois contrôles**. Les trois notebooks s’enchaînent dans le même noyau et affichent leurs tableaux de résultats. Le moteur Docker local traite les pièces et le rapport complet d’un décompte reste disponible dans la variable `rapport`.

La cellule de paramètres du premier notebook permet de lancer une série de décomptes. Le bordereau est lu une fois et le résultat de chaque décompte sert de référence au fichier suivant. Les résultats de la série se retrouvent dans `rapport_serie`. Videz `chemins_decomptes` et les chemins individuels pour afficher le formulaire de dépôt, ou activez `mode_demo = True` pour essayer le circuit avec des pièces fictives.

### Extraction de documents dans la plateforme

Le Bureau d’ordre peut ouvrir [Extraction de documents](http://localhost:8000/tests/extraction) et choisir **Texte libre**, **Décompte**, **Facture** ou **Bordereau de prix**. La Direction du marché dispose du profil **Bordereau de prix** dans son menu **Extraction de bordereau**. L’aperçu d’un fichier Excel `.xlsx` affiche les prestations lues et les points à vérifier. Il utilise la même lecture que la création d’un marché, sans créer de dossier ni conserver le fichier.

Un bordereau doit fournir les colonnes **Code**, **Quantité** et **Prix unitaire (DH)** ou **Prix unitaire HT**. Les colonnes **Désignation**, **Unité** et **Montant total (DH)**, ainsi que la valeur de la ligne **TOTAL GÉNÉRAL**, sont reprises lorsqu’elles sont disponibles. Les montants figurent aussi dans le bordereau enregistré lors de la création du marché. Si une formule Excel n’a pas de valeur enregistrée dans le classeur, le total est signalé dans l’aperçu.

Les profils **Décompte** et **Facture** exigent un PDF. Le profil **Facture** affiche le client, le projet, l’ICE, les références de la facture, la désignation des travaux et les montants lus. Le tableau compare la TVA calculée et le TTC attendu aux montants inscrits sur la facture. Ce test se fait à partir de la facture seule.

Le tableau **Décompte** utilise les colonnes Page, Code, Famille, Sous-famille, Désignation, Unité, Quantité du marché, Quantité précédente, Quantité du mois, Quantité cumulée, Prix unitaire HT et Montant HT. Famille, Sous-famille et Désignation sont reprises lorsqu’elles figurent sur l’original. Les variantes d’en-tête comme `S.Famille`, `P.U H.T.V.A` et `Montant H.T.V.A` sont reconnues. Une page sans en-tête peut reprendre la structure d’une page précédente du même PDF si ses lignes correspondent aux colonnes reconnues. Les totaux HT lus et les points à vérifier apparaissent sous le tableau. Le JSON de l’API reste accessible.

Le service redresse les scans lorsqu’il peut déterminer leur orientation. Les tableaux denses peuvent être lus par sections, avec un délai d’OCR pouvant atteindre dix minutes par décompte multipage.

Un tiret seul dans une cellule numérique est lu comme zéro. Une valeur négative conserve son signe, et une cellule vide ou illisible reste à vérifier. Les tableaux de bordereau, décompte et facture affichent les valeurs décimales avec deux chiffres après la virgule. Les données utilisées dans les calculs et dans le JSON conservent leur précision.

Le profil **Texte libre** accepte aussi les images fixes JPG, JPEG et PNG jusqu’à 32 mégapixels. Si GLM-OCR dépasse son délai sur une image ou ne peut pas terminer, le test peut afficher une transcription de secours avec **Tesseract**. L’option **Mode OCR strict** utilise exclusivement GLM-OCR pour lire le document. Ce test ne crée aucun dossier.

## Architecture MVC et tests des API

| Couche | Plateforme web | Service documentaire |
| --- | --- | --- |
| Modèles | `web-python/app/models/` contient les modèles SQLAlchemy. | `ai-service/app/models/` contient les données des décomptes, bordereaux et factures. |
| Schémas | `web-python/app/schemas/forms.py` décrit les formulaires dans OpenAPI. | `ai-service/app/schemas/` définit les entrées et sorties Pydantic du contrôle et des extractions. |
| Accès aux données | `web-python/app/db/database.py` configure les connexions, sessions et schémas SQL. | `ai-service/app/db/model_store.py` gère les poids GLM-OCR. Le traitement OCR n’utilise pas de base SQL. |
| Vues | `web-python/app/views/` réunit le rendu HTML, les gabarits Jinja et les ressources du navigateur. | Les contrôleurs sérialisent les résultats en JSON selon les schémas de réponse. |
| Contrôleurs | `web-python/app/controllers/` répartit les routes entre navigation, comptes, marchés, décomptes et aperçu d’extraction. | `ai-service/app/controllers/` distingue les extractions du contrôle contractuel. |
| Services | `web-python/app/services/` regroupe l’authentification et le traitement des marchés, des décomptes et des factures. Le worker appelle la même logique métier. | `ai-service/app/services/` exécute les contrôles et extractions. La commande `app.glm_ocr` permet d’installer les poids. |
| Utilitaires | `web-python/app/utils/` rassemble les formulaires HTTP, la gestion des fichiers et les nombres métier. | `ai-service/app/utils/` rassemble la préparation des images et les réponses d’erreur. |

Les deux `main.py` assemblent les routeurs FastAPI. Les services web et documentaire ont chacun leur suite `pytest`. [Article MVC de VerticalServe](https://verticalserve.medium.com/building-a-python-fastapi-crud-api-with-mvc-structure-13ec7636d8f2) · [Guide FastAPI sur `APIRouter`](https://fastapi.tiangolo.com/tutorial/bigger-applications/)

Pour activer les interfaces de test sur une installation Docker locale avec GPU, exécutez depuis la racine du projet. En mode CPU, retirez `-f compose.gpu.yaml`.

```sh
docker compose -f compose.yaml -f compose.gpu.yaml -f compose.api-test.yaml up -d --build --wait
```

- **Web** — Connectez-vous avec un compte Direction ou Bureau d’ordre, puis ouvrez [Swagger Web](http://localhost:8000/docs). Les routes métier renvoient des pages HTML, des fichiers ou des redirections `303`. Pour envoyer un `POST` authentifié, utilisez le jeton de la session fourni par [GET /api/csrf](http://localhost:8000/api/csrf).
- **OCR et contrôles** — Ouvrez [Swagger du service documentaire](http://localhost:8001/docs) ou le dossier `AI Service (FastAPI)` dans la collection Postman. Pour extraire un document, sélectionnez un fichier dans le champ `file`. Dans Postman, utilisez **Body → form-data**, type **File**, et laissez Postman générer l’en-tête `Content-Type`.
- **Factures et décomptes** — Ouvrez [Swagger du microservice](http://localhost:8002/docs) ou le dossier `Invoice Service (FastAPI)` de la collection Postman. L’aperçu web se trouve dans **Extraction de documents**.
- **Postman** — Ouvrez la collection `Controle Decomptes API` et sélectionnez l’environnement `controle-decomptes-local`. Avant le premier `POST /login`, récupérez le champ caché `csrf_token` de `GET /login` dans la même session Postman. Après connexion, actualisez la variable avec `GET /api/csrf`. Récupérez `market_identity` et `statement_identity` dans le formulaire du dossier ciblé avant une suppression. Utilisez des dossiers de test pour les requêtes d’écriture.

### Requêtes POST du service documentaire

| Route | Corps de la requête |
| --- | --- |
| `/extract-invoice` sur le port `8002` | `file` avec la facture ou le décompte. En mode `mixte`, `file` contient la facture et `decomptes` contient un à cinq PDF de décompte. |
| `/extract-board` | `file` avec le bordereau XLSX |
| `/extract-document` | `file` avec un PDF, ou un JPG, JPEG ou PNG pour `profile=texte`. `profile` accepte `texte`, `decompte`, `facture` et `synthese`. `allow_fallback` est un booléen facultatif. Ces deux paramètres figurent dans l’URL. |
| `/check` | JSON avec `lines` et `contract`. `previous_statement` et `totals` sont facultatifs. L’exemple fourni affiche `CONFORME`. |

Les routes d’extraction acceptent des fichiers jusqu’à 20 Mio chacun en `multipart/form-data`. En cas de réponse `422`, consultez `detail` pour identifier la pièce ou le paramètre à corriger.

Pour tester `/check` dans Swagger, utilisez l’exemple JSON fourni ou saisissez les données d’origine avec leur précision complète. Le Bureau d’ordre lance le contrôle depuis le dépôt pour comparer les quantités et prix lus sans l’arrondi de l’export JSON. Le contrôle utilise aussi les totaux HT lus et la référence au décompte précédent lorsqu’elle est disponible.

### Tester les factures et décomptes dans Postman

1. Sélectionnez l’environnement `controle-decomptes-local`, puis **Invoice Service (FastAPI) → Extract invoice**. L’adresse est `POST http://localhost:8002/extract-invoice`.
2. Dans **Params**, renseignez `type_document` avec l’une des valeurs ci-dessous. Le paramètre facultatif `strict_ocr=true` active la lecture exclusivement avec GLM-OCR.
3. Dans **Body → form-data**, joignez les fichiers de type **File**, puis cliquez sur **Send**. Ouvrez **Visualization** pour lire les tableaux.

| `type_document` | Champ `file` | Champ `decomptes` | Réponse JSON |
| --- | --- | --- | --- |
| `facture` (par défaut) | Facture PDF | | Tableau contenant la fiche de la facture |
| `decompte` | Décompte PDF | | Tableau des lignes du décompte |
| `synthese` | Synthèse PDF | | Tableau récapitulatif à cinq champs, avec séparateurs vides |
| `mixte` | Facture PDF | Activer le champ et sélectionner un à cinq décomptes PDF | Objet avec `facture` et `decomptes`. Chaque décompte fournit `fichier` et `lignes`. |

Le lot mixte est limité à 100 Mio et les décomptes sont retournés dans l’ordre du dépôt. Chaque prestation reconnue produit un objet JSON avec exactement six clés. Les quantités, le prix et le montant HT sont des chaînes à deux décimales séparées par un point. Un tiret numérique vaut `"0.00"` et une valeur absente ou illisible vaut `""`.

```json
[
  {
    "code": "E1-1",
    "previous_quantity": "2535.00",
    "month_quantity": "1677.43",
    "cumulative_quantity": "4212.43",
    "unit_price": "65.00",
    "amount": "273807.96"
  }
]
```

Pour un décompte seul, activez la ligne `file` de type **File** et laissez `decomptes` désactivé. Dans **Test Results**, une assertion signale les PDF pour lesquels aucune prestation n’a été reconnue.

Pour une synthèse, ouvrez **Invoice Service (FastAPI) → Extract synthesis** dans Postman. Paramétrez `type_document=synthese`, joignez le PDF au champ `file`, puis consultez JSON ou Visualization. Les champs sont `object`, `percentage`, `date roll-up`, `previous roll-up` et `situation counts`. Chaque ligne physiquement vide dans la grille produit un objet dont les cinq valeurs sont `""`. Les montants négatifs sont conservés, les tirets numériques sont convertis en `"0.00"` et le libellé de garantie `CB` est conservé dans le pourcentage.

La fiche de facture contient les neuf champs ci-dessous. Les prestations sont affichées dans l’ordre de lecture, séparées par un retour à la ligne.

```json
[
  {
    "code": "RBMVRJTXBYTR1529",
    "Num_Facture": "FAC-2024-12345",
    "Date_Facture": "26/06/2024",
    "Montant_HT": "1500.00",
    "Montant_TVA": "300.00",
    "Montant_TTC": "1800.00",
    "Client": "Client exemple",
    "Fournisseur": "",
    "Prestation": "Travaux de béton"
  }
]
```

Vous pouvez vérifier le démarrage du conteneur avec [GET /health](http://localhost:8002/health). Le port hôte `8002` est activé par `compose.api-test.yaml`. Le serveur web et le worker utilisent l’adresse interne `http://invoice:8002`.

### Exécuter les suites automatisées

```sh
cd ai-service
python -m pip install -r requirements-dev.txt
python -m pytest
```

```sh
cd web-python
python -m pip install -r requirements-dev.txt
python -m pytest
```

Les tests du serveur web utilisent SQLite. Le démarrage Docker initialise le schéma compatible sur SQL Server. Utilisez `docker compose ps --all` pour vérifier les services, puis **Extraction de documents** pour vérifier la transcription avec GLM-OCR.
