# Contrôle des décomptes

Plateforme interne de contrôle mensuel des décomptes de marchés. La Direction marché crée le marché avec le bordereau de l’appel d’offres. Le Bureau d’ordre dépose et contrôle les pièces des marchés qui lui sont attribués, puis valide, demande une correction ou rejette le décompte. Le fichier original, son empreinte SHA-256, les versions, les corrections et les décisions restent consultables selon les habilitations.

## Démarrage local

Docker Desktop doit utiliser des conteneurs Linux x86-64. Docker Compose construit le serveur web et le worker Python, le service documentaire FastAPI et SQL Server 2022. L’interface est rendue par Jinja2. Le serveur Python accède à SQL Server via SQLAlchemy et Microsoft ODBC Driver 18. Le service documentaire exécute GLM-OCR avec Transformers et PyTorch.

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

### Mise à niveau d’une installation existante

Terminez les analyses en cours avant de redémarrer la pile. Conservez la clé `CONTROLE_APP_KEY` et les volumes `sqlserver-data` et `dossier-files`. La commande Python d’initialisation complète le schéma de manière additive. Les comptes, habilitations, marchés, versions, pièces privées et décisions existants sont repris. Après le démarrage du nouveau serveur, reconnectez-vous avec votre compte.

Les originaux Excel historiques sont téléchargeables. Le format Excel est accepté pour le retraitement des décomptes et des factures déjà déposés.

## Comptes et référentiel

La plateforme donne accès aux comptes de la Direction marché et du Bureau d’ordre. Chaque compte accède aux marchés qui lui sont affectés. La Direction marché crée un marché depuis **Marchés → Nouveau marché** avec son code, son intitulé, son client, son prestataire, son montant HT, sa date de début, son échéance et le bordereau de l’appel d’offres en PDF, JPG, JPEG ou PNG. La création exige de sélectionner un compte existant du Bureau d’ordre. La section **Bureau d’ordre** de la fiche permet aussi d’affecter un compte à un marché déjà enregistré. Le marché et sa première version sont créés ensemble après validation du code, de la désignation, de l’unité et du prix unitaire HT de chaque ligne du bordereau. Si le bordereau est lu par OCR, le dossier invite à comparer les lignes avec l’original. La première version s’applique dès le mois de début du marché. Le Bureau d’ordre traite les décomptes et prend la décision. La Direction marché consulte les résultats de ses marchés.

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
    {"code": "A102", "designation": "Prestation fictive", "unit": "m3", "unit_price": "250.00"}
  ]
}
```

Chaque utilisateur peut modifier son profil et son mot de passe, puis activer la double authentification avec une application compatible TOTP. Pour les e-mails de réinitialisation, renseignez `SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM`, les identifiants SMTP éventuels et `CONTROLE_PUBLIC_URL` dans `.env`. Activez `CONTROLE_COOKIE_SECURE=1` lorsque l’URL est servie en HTTPS.

## Contrôles de la version

Depuis **Décomptes**, le Bureau d’ordre sélectionne le marché, ajoute jusqu’à cinq décomptes et indique le mois associé à chaque fichier. Il peut joindre la facture au dépôt ou depuis le dossier modifiable. La validation exige une facture conforme pour chaque décompte. Les deux pièces acceptent les formats PDF, JPG, JPEG et PNG. **Commencer le traitement** enregistre le lot et lance la file d’analyse. Le lot est limité à 100 Mio, factures comprises.

Dans le tableau détaillé, les blocages apparaissent en rouge, les alertes en ambre et les erreurs de code en violet, avec une explication sur la ligne concernée.

Le décompte doit porter les colonnes **Code**, **Unité**, **Quantité du marché**, **Quantité précédente**, **Quantité du mois**, **Quantité cumulée**, **Prix unitaire HT** et **Montant HT**. Une colonne Désignation peut les compléter. Les résultats de lecture des scans requièrent une revue humaine. Les fichiers sont limités à 20 Mio, les PDF à 50 pages, les images fixes à 32 mégapixels et les décomptes à 2 000 lignes. Chaque image correspond à une page.

1. Le moteur compare les codes et les prix unitaires HT au bordereau. Un écart de prix est bloquant.
2. La **Quantité précédente** attendue reprend la **Quantité cumulée** du même code dans la version active du dernier décompte validé du marché avant la période contrôlée. La valeur attendue est zéro si ce décompte n’existe pas ou si le code y est absent. Un cumul manquant ou ambigu entraîne une alerte que le Bureau d’ordre doit justifier avant validation. Le moteur vérifie que la quantité précédente déclarée plus la quantité du mois donne le cumul déclaré et que le montant HT de la ligne correspond au cumul déclaré multiplié par le prix unitaire HT déclaré.
3. La fiche affiche la somme des montants HT des lignes et les totaux déclarés. Le moteur compare la somme au total du décompte et contrôle les sous-totaux identifiés sur chaque page. Si chaque ligne appartient à une page dotée d’un total déclaré, ces totaux peuvent fournir la base HT du décompte. Le Bureau d’ordre confirme ou corrige les données lues à partir de l’original. Pour une facture jointe, le moteur rapproche son HT de celui du décompte et contrôle **TTC = HT + TVA**. Lorsqu’un taux unique est disponible, il multiplie le HT par ce taux divisé par 100 et arrondit la TVA au centime.

Les anomalies bloquantes, les écarts de calcul et les lectures incertaines doivent être résolus avant validation. La validation revérifie le décompte de référence dans une transaction. Elle refuse une validation rétroactive si une période ultérieure est déjà validée.

Cette version retient une précision maximale de six décimales et une comparaison exacte sans tolérance. Ces choix, les formats de bordereau et le taux d’extraction sur les scans restent à confirmer avec le métier avant une recette de production. SQL Server Developer et le certificat local sont destinés au développement.

## Analyse assistée par un modèle local

Le service lit directement le texte des PDF natifs exploitables. GLM-OCR reconnaît les tableaux des décomptes et bordereaux et transcrit les factures dans les photos et les pages numérisées. Tesseract prend le relais si GLM-OCR est indisponible ou si sa transcription est inexploitable. [Fiche GLM-OCR de Z.ai](https://huggingface.co/zai-org/GLM-OCR)

La commande `python -m app.glm_ocr` télécharge les poids Safetensors officiels de `zai-org/GLM-OCR` dans le volume `glm-ocr-model`. Le téléchargement initial représente environ 2,65 Go. Une révision précise est fixée dans le code. Pendant l’analyse, Transformers lit les poids et exécute l’inférence dans le service local.

Pour réutiliser des poids déjà téléchargés sur la machine hôte, renseignez `GLM_OCR_HOST_MODEL_DIR` avec le chemin absolu de leur dossier dans `.env`. Pour une exécution directe en Python, installez `requirements.txt` et `requirements-ocr.txt` depuis `ai-service`. `GLM_OCR_MODEL_DIR` indique le dossier local des poids et `GLM_OCR_DEVICE` sélectionne `auto`, `cpu` ou `cuda` selon le PyTorch installé.

## Vérifications locales

Ouvrez [Test d’extraction](http://localhost:8000/tests/extraction) après connexion. **Texte libre** et **Bordereau de prix** sont disponibles pour les comptes connectés. Le Bureau d’ordre dispose aussi des profils **Décompte** et **Facture**.

Le test utilise **GLM-OCR** et affiche le résultat JSON. Pour une image, si le modèle dépasse son délai ou ne peut pas terminer, le test affiche le texte brut reconnu par **Tesseract**, avec le moteur utilisé et un point à vérifier. Avec le profil Docker GPU, GLM-OCR dispose de 160 secondes avant ce secours. Cochez **GLM-OCR uniquement pour les images** pour consacrer jusqu’à 10 minutes au modèle. Ce test ne crée aucun dossier.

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

Les tests du serveur web utilisent SQLite. Le démarrage Docker initialise le schéma compatible sur SQL Server. Utilisez `docker compose ps --all` pour vérifier les services, puis **Test d’extraction** pour vérifier la transcription avec GLM-OCR.
