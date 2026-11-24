# Contrôle des décomptes

Plateforme interne de contrôle mensuel des décomptes de marchés. Le Bureau d’ordre dépose le document et suit son traitement. La Direction marché examine les lignes et les anomalies, puis valide ou refuse le décompte. Le fichier original, son empreinte SHA-256, les versions, les corrections et les décisions restent consultables selon les habilitations.

## Démarrage local

Docker Desktop doit utiliser des conteneurs Linux x86-64. Docker Compose construit les images Laravel et FastAPI avec leurs dépendances, notamment PDO_SQLSRV, Microsoft ODBC Driver 18 et Tesseract français.

Copiez `.env.example` en `.env`. Renseignez `CONTROLE_APP_KEY` avec 32 octets aléatoires encodés en base64 et préfixés par `base64:`. Choisissez deux mots de passe SQL différents et complexes. `CONTROLE_DB_PASSWORD` accepte 16 à 128 caractères alphanumériques ou parmi `_@!#%+=.,-`. Les ports Web et SQL sont configurables dans le même fichier.

```sh
docker compose build web ai
docker compose up -d --wait
docker compose ps --all
```

Ouvrez [l’application locale](http://localhost:8000). Les services `sql-init` et `migrate` doivent se terminer avec le code 0. Le worker traite les extractions asynchrones. Les volumes Docker conservent la base SQL Server et les originaux privés après `docker compose down`. Le service FastAPI est accessible uniquement sur le réseau Docker du projet.

## Comptes et référentiel

Pour tester le circuit sur le bordereau fictif `M-001`, chargez le jeu de démonstration et provisionnez un compte par rôle. La commande demande le mot de passe de manière interactive.

```sh
docker compose exec web php artisan db:seed --class=DemoSeeder
docker compose exec web php artisan controle:utilisateur bureau@example.test bureau_ordre --marche=M-001
docker compose exec web php artisan controle:utilisateur direction@example.test direction --marche=M-001
```

Pour charger un bordereau issu du référentiel source, fournissez un JSON UTF-8 à la commande `controle:referentiel`. Les versions déjà importées sont conservées. Un nouveau dépôt sélectionne le bordereau applicable à sa période et conserve ce lien contractuel.

```sh
docker compose exec -T web php artisan controle:referentiel - < bordereau.json
```

Sous PowerShell, transmettez le fichier UTF-8 avec `Get-Content`.

```powershell
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Get-Content -LiteralPath bordereau.json -Raw -Encoding UTF8 | docker compose exec -T web php artisan controle:referentiel -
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

## Contrôles de la version

Le fichier XLSX doit porter les colonnes **Code**, **Unité**, **Quantité**, **Quantité précédente**, **Quantité du mois**, **Quantité cumulée**, **Prix unitaire HT** et **Montant HT**. Une colonne Désignation peut les compléter. Les tableaux des PDF natifs sont extraits localement. Les scans passent par Tesseract et requièrent une revue humaine. Les fichiers sont limités à 20 Mio, les PDF à 50 pages et les décomptes à 2 000 lignes.

Le moteur compare les codes et les prix au bordereau en décimal exact. La précédente attendue est la somme des valeurs **Quantité** des versions antérieures actives et validées, par marché et par code. Il contrôle séparément le cumul déclaré et le montant HT. Une alerte d’historique peut être justifiée par la Direction marché. Les erreurs de code, doublons, prix différents, écarts de calcul et données critiques à revoir doivent être résolus avant validation. La validation revérifie l’historique dans une transaction. Elle refuse une validation rétroactive si une période ultérieure est déjà validée.

Cette version retient une précision maximale de six décimales, une comparaison exacte sans tolérance et l’historique des validations actives. Ces choix, les formats de bordereau et le taux d’extraction sur les scans restent à confirmer avec le métier avant une recette de production. SQL Server Developer et le certificat local sont destinés au développement.

## Vérifications locales

```sh
cd ai-service
python -m pip install -r requirements-dev.txt
python -m pytest
```

```sh
cd web-app
composer install
npm ci
php artisan wayfinder:generate
php artisan test
npm run types:check
npm run build
```

Les tests Laravel utilisent SQLite en mémoire. Le démarrage Docker applique les migrations sur SQL Server. Pour vérifier l’état des services et la langue OCR locale, utilisez `docker compose ps --all` et `docker compose exec -T ai tesseract --list-langs`.
