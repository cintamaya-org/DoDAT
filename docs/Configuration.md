<!--
SPDX-FileCopyrightText: 2026 Cintamaya <contact@cintamaya.com>
SPDX-FileCopyrightText: 2026 Baptiste COQUELET <github.com/BaptisteCoquelet>
SPDX-License-Identifier: CC-BY-ND-4.0
-->

# Configuration

**Public visé :** développeurs et exploitants.  
**Objectif :** décrire chargement, variables essentielles et fichiers de configuration runtime.  
**Sources de vérité :** `cintafactory/settings.py`, `.env.exemple`, fichiers Compose et modules `cintafactory/*config*.py`.  
**Dernière vérification :** 20 août 2026.

## Chargement

Django charge, sans écrasement des variables déjà présentes :

1. `cintafactory/.env` ;
2. `.env` à la racine du dépôt.

L'environnement du processus garde priorité. Docker Compose lit aussi `.env` pour substituer ses `${VARIABLES}` avant lancement des conteneurs.

Copier `.env.exemple` vers `.env`, puis remplacer toutes les valeurs factices. Ne jamais versionner `.env`, jetons, mots de passe ou clés JWT.

Booléens Django acceptés comme vrais : `1`, `true`, `yes`, `on`, sans distinction de casse.

## Configuration minimale

| Variable | Obligatoire | Défaut | Usage |
| --- | --- | --- | --- |
| `DJANGO_SECRET_KEY` | Oui | Aucun | Signature Django. Démarrage échoue si absent. |
| `DJANGO_DEBUG` | Non | `False` | Debug Django. Toujours faux en production. |
| `DJANGO_ALLOWED_HOSTS` | Production | `localhost` hors debug | Hôtes HTTP autorisés, séparés par virgules. |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Selon exposition | Dérivé des hôtes | Origines avec schéma, séparées par virgules. |
| `DJANGO_SETTINGS_MODULE` | Conteneur | `cintafactory.settings` dans Compose | Module de réglages. |
| `RUN_MIGRATIONS` | Conteneur | Selon Compose | Lance migrations dans entrypoint. |
| `COLLECT_STATIC` | Conteneur | Selon Compose | Lance collecte statique dans entrypoint. |

## Workflows d’approbation DAT

| Variable | Défaut | Usage |
| --- | --- | --- |
| `DAT_WORKFLOW_CONFIG` | Vide | Chemin du sélecteur JSON de la bibliothèque. |
| `DAT_WORKFLOW_JSON` | Vide | Surcharge historique. Pointe directement vers un fichier de workflow et prend priorité sur le sélecteur. |
| `DAT_WORKFLOW_REQUIRE_SECTION_REFERENTS` | `0` | Avec `1`, les étapes déclarant `"approvers": {"section_referent": true}` attendent un référent actif affecté à la section et son approbation. Avec `0`, ces étapes sont franchies dès que leurs dépendances sont satisfaites. |
| `WORKFLOW_SNAPSHOT_MAX_BYTES` | `67108864` (64 Mio) | Taille cumulée maximale des fichiers conservés dans une copie de revue. |

La priorité de chargement est `sync_workflows --json`, puis `DAT_WORKFLOW_JSON`, `DAT_WORKFLOW_CONFIG`, le sélecteur local `cintafactory/conf/workflows.json` et enfin le sélecteur livré `cintafactory/workflows/config/workflows.json`.

### Sélectionner un circuit

Le circuit par défaut est `cintafactory/workflows/config/dat-validation.json`. Pour choisir le circuit parallèle livré, modifier le fichier `workflows.json` dans ce même dossier.

```json
{"active_workflow": "parallel-review.json"}
```

Le sélecteur et les définitions résident dans le même dossier. `active_workflow` contient uniquement un nom de fichier JSON. Pour ajouter un circuit, copier une définition, conserver `"code": "dat-validation"` et adapter ses étapes, cibles et rôles. Chaque approbation peut définir `on_reject` avec le mode `return` et une étape antérieure, `block` et des rôles autorisés à reprendre, ou `close` pour clore le DAT. Le mode par défaut est `close`.

### Utiliser une bibliothèque avec Compose

En développement, le répertoire du projet Django est déjà monté dans le service `web`. Le chemin local `cintafactory/conf/workflows.json` y est accessible sous `/app/conf/workflows.json`.

En production, Compose monte déjà `cintafactory/workflows/config/` depuis l’hôte, en lecture seule dans le service web. Modifier les JSON dans ce dossier permet de changer le circuit sans reconstruire l’image. Pour utiliser un autre dossier de l’hôte, ajouter une surcharge Compose.

```yaml
services:
  web:
    volumes:
      - /srv/dodat/workflows:/etc/dodat/workflows:ro
```

Ajouter la surcharge à la commande Compose habituelle avec `-f` et définir `DAT_WORKFLOW_CONFIG=/etc/dodat/workflows/workflows.json` dans le fichier d’environnement utilisé par Compose. Laisser `DAT_WORKFLOW_JSON` vide pour utiliser le sélecteur. Pour un profil avec service `worker`, ajouter le même montage à ce service si la bibliothèque se trouve hors du répertoire Django monté. Recréer les services Django après un changement d’environnement ou de montage.

### Valider et publier

Depuis le répertoire qui contient `manage.py`, vérifier le fichier sélectionné puis publier.

```bash
python manage.py sync_workflows --check
python manage.py sync_workflows
```

La vérification contrôle notamment les dépendances, les rôles et les cibles et affiche le nombre de DAT ouverts à redémarrer. La publication active la version sélectionnée pour les nouveaux DAT et redémarre les DAT ouverts qui utilisent un autre circuit. Les DAT clôturés conservent leur version et leur historique. Le réglage global des référents s’applique aussi aux circuits actifs épinglés qui déclarent ces étapes. Pour le contrat JSON et la procédure de bascule, voir [Workflows DAT](Workflow.md).

## Base de données

Le mode de connexion est explicite :

- `DB_MODE=local` (défaut) conserve le conteneur PostgreSQL fourni par Compose ;
- `DB_MODE=external` connecte Django directement à un serveur PostgreSQL joignable depuis le réseau des conteneurs. En mode scaling, PgBouncer local est alors désactivé et Django se connecte directement à PostgreSQL.

| Variable | Défaut | Usage |
| --- | --- | --- |
| `DB_MODE` | `local` | `local` ou `external`. Toute autre valeur bloque le démarrage. |
| `DATABASE_HOST` | `db` en local | Nom ou adresse du serveur PostgreSQL. Obligatoire en mode externe. |
| `DATABASE_PORT` | `5432` | Port PostgreSQL, compris entre `1` et `65535`. |
| `DATABASE_NAME` | `POSTGRES_DB`, sinon vide | Base de données. Obligatoire en mode externe. |
| `DATABASE_USER` | `POSTGRES_USER`, sinon vide | Utilisateur PostgreSQL. Obligatoire en mode externe. |
| `DATABASE_PASSWORD` | `POSTGRES_PASSWORD`, sinon vide | Mot de passe. Peut être vide si l'authentification PostgreSQL le permet. |
| `DATABASE_SSLMODE` | `prefer` en local, `require` en externe | `disable`, `allow`, `prefer`, `require`, `verify-ca` ou `verify-full`. |
| `DATABASE_WAIT_TIMEOUT` | `120` secondes | Durée maximale d'attente d'une connexion DB au démarrage. |

En mode local, les variables `POSTGRES_DB`, `POSTGRES_USER` et `POSTGRES_PASSWORD` servent à initialiser le conteneur PostgreSQL et restent les valeurs de repli de Django. En mode externe, le serveur, la base, l'utilisateur, les permissions et les sauvegardes doivent être préparés hors de Compose. `DATABASE_URL` n'est pas une interface supportée.

### Exemple PostgreSQL externe

Dans `.env`, remplacer les valeurs d'exemple par celles fournies par l'administrateur PostgreSQL :

```dotenv
DB_MODE=external
DATABASE_HOST=postgres.example.internal
DATABASE_PORT=5432
DATABASE_NAME=cintafactory
DATABASE_USER=cintafactory_app
DATABASE_PASSWORD=replace-with-db-password
DATABASE_SSLMODE=require
DATABASE_WAIT_TIMEOUT=120
```

L'utilisateur doit disposer uniquement des permissions nécessaires à l'application. Le serveur PostgreSQL doit autoriser le réseau des conteneurs dans son pare-feu et les identifiants doivent rester dans un gestionnaire de secrets. L'exploitant externe reste responsable du provisionnement, des migrations, des sauvegardes/restaurations, de la supervision, des mises à jour et des règles réseau.

### Commandes Compose

Développement avec PostgreSQL fourni par Compose :

```bash
docker compose -f docker-compose.dev.yml up -d --build
```

Développement avec PostgreSQL externe :

```bash
docker compose -f docker-compose.dev.yml -f docker-compose.dev.external.yml up -d --build
```

Scaling avec la base locale et PgBouncer :

```bash
docker compose -f docker-compose.scaling.dev.yml up -d --build
```

Scaling avec PostgreSQL externe, sans conteneur `db` ni PgBouncer :

```bash
docker compose -f docker-compose.scaling.dev.yml -f docker-compose.scaling.dev.external.yml up -d --build
```

Les fichiers externes utilisent la fusion Compose `!override` pour retirer uniquement les dépendances liées à la base. Ils nécessitent une version récente de Docker Compose v2. Le fichier de déploiement utilise déjà une base PostgreSQL externe : renseigner les mêmes variables `DB_MODE` et `DATABASE_*` dans `deploy/env/prod.env` ou `deploy/env/test.env`.

### TLS PostgreSQL

Utiliser au minimum `DATABASE_SSLMODE=require` pour une base externe sur un réseau non totalement isolé. `require` chiffre la connexion, mais ne vérifie pas l'autorité de certification ni le nom d'hôte. Préférer `verify-full` lorsque le certificat et l'autorité de certification sont disponibles dans l'image ; `verify-ca` vérifie l'autorité sans vérifier le nom d'hôte. Réserver `disable` à un réseau maîtrisé et isolé. Ne pas utiliser `prefer` comme choix explicite pour une base externe si le chiffrement est obligatoire.

Le démarrage appelle `wait_for_database` et n'inscrit pas les mots de passe dans les logs. Avec `RUN_MIGRATIONS=1`, les migrations sont exécutées après que la connexion est disponible. La commande `sync_workflows --upgrade-legacy` finalise ensuite la bascule automatique des anciens circuits vers le graphe actif avant le démarrage de l'application. L'exploitant de la base externe définit la fenêtre d'exécution des migrations.

## Sécurité HTTP et secrets

| Variable | Défaut | Recommandation production |
| --- | --- | --- |
| `DJANGO_ENFORCE_STRICT_SECRETS` | `0` | `1` |
| `DJANGO_ENFORCE_STRICT_HTTP` | `0` | `1` |
| `SECURE_HSTS_SECONDS` | `31536000` en mode strict, sinon `0` | Conserver après validation HTTPS. |
| `SECURE_HSTS_INCLUDE_SUBDOMAINS` | Activé en mode strict | Vérifier tous sous-domaines. |
| `SECURE_HSTS_PRELOAD` | Activé en mode strict | Activer seulement si domaine prêt. |
| `SECURE_REFERRER_POLICY` | `strict-origin-when-cross-origin` | Conserver sauf besoin documenté. |
| `SECURE_CROSS_ORIGIN_OPENER_POLICY` | `same-origin` | Conserver sauf intégration testée. |
| `SESSION_COOKIE_SECURE` | Suit mode strict | `1` |
| `SESSION_COOKIE_HTTPONLY` | `1` | `1` |
| `SESSION_COOKIE_SAMESITE` | `Lax` | Adapter seulement pour flux cross-site maîtrisé. |
| `CSRF_COOKIE_SECURE` | Suit mode strict | `1` |
| `CSRF_COOKIE_HTTPONLY` | `1` | `1` |
| `CSRF_COOKIE_SAMESITE` | `Lax` | Conserver selon auth. |
| `CSRF_USE_SESSIONS` | `1` | `1` |

Mode strict refuse notamment wildcard dans `ALLOWED_HOSTS`, origine CSRF HTTP, cookies non sécurisés et secrets SeaweedFS trop courts. Clés JWT SeaweedFS doivent contenir au moins 32 caractères.

## Stockage SeaweedFS

| Variable | Défaut | Sens |
| --- | --- | --- |
| `SEAWEEDFS_FILER_URL` | `http://seaweedfs:8888` | URL interne serveur. |
| `SEAWEEDFS_PUBLIC_URL` | URL interne | URL utilisée pour liens publics signés. |
| `SEAWEEDFS_PUBLIC_URL_PP` | `http://localhost:8888` | URL publique notamment utilisée pour images/profils et CSP. |
| `SEAWEEDFS_BASE_DIR` | `media` | Préfixe de stockage. |
| `SEAWEEDFS_TIMEOUT` | `30` | Timeout HTTP, secondes. |
| `SEAWEEDFS_JWT_WRITE_KEY` | Vide | Clé opérations écriture/suppression. |
| `SEAWEEDFS_JWT_READ_KEY` | Vide | Clé opérations lecture. |
| `SEAWEEDFS_JWT_TTL_SECONDS` | `60` | Durée JWT service. |
| `SEAWEEDFS_PUBLIC_JWT_TTL_SECONDS` | `300` | Durée URL publique signée. |

Compose configure aussi clés volume `SEAWEEDFS_VOLUME_JWT_*`, ports et origines CORS. Utiliser clés distinctes lecture/écriture et filer/volume.

## Uploads et antivirus

| Variable | Défaut | Sens |
| --- | --- | --- |
| `CLAMAV_HOST` | `clamav` | Hôte scanner. |
| `CLAMAV_PORT` | `3310` | Port clamd. |
| `CLAMAV_TIMEOUT` | `30` | Timeout d'une commande. |
| `CLAMAV_RETRY_COUNT` | `5` | Nouvelles tentatives après échec. |
| `CLAMAV_RETRY_DELAY` | `1.0` | Pause entre tentatives. |

Les fichiers sont transmis directement à `clamd` avec `INSTREAM`; aucun répertoire temporaire partagé n'est requis. `StreamMaxLength` de ClamAV doit être supérieur ou égal à la taille maximale des pièces jointes configurée.

Deux limites existent :

- `conf/upload.json:max_file_size_mb`, défaut 200 MB : limite générique par fichier du handler Django ;
- limite pièces jointes DAT, défaut 25 MB dans `dat/attachments.py`.

Réglages Django `DAT_ATTACHMENT_MAX_SIZE_BYTES`, `ATTACHMENT_QUARANTINE_ENABLED` et `ATTACHMENT_QUARANTINE_MAX_BYTES` sont lus par code mais ne sont pas actuellement reliés à des variables d'environnement dans `settings.py`. Ajouter mapping explicite avant de compter sur une variable `.env` homonyme.

## draw.io

| Variable | Défaut | Sens |
| --- | --- | --- |
| `DRAWIO_BASE_URL` | `http://drawio:8080` | URL interne. |
| `DRAWIO_PUBLIC_URL` | URL interne | URL navigateur ou proxy Django. |
| `DRAWIO_LIBS` | `general` | Bibliothèques intégrées. |
| `DRAWIO_CLIBS` | Vide | URLs de bibliothèques XML, séparées par virgules. |
| `DRAWIO_EXPORT_DELETE_OLD` | `1` | Nettoyage anciens exports. |

`DRAWIO_EXPORT_URL` est construit en code vers `http://drawio-export:8000/export`; aucune variable directe homonyme n'est lue dans `settings.py`.

## Modules facultatifs : ArchForge et DoAI

ArchForge et DoAI sont des applications séparées, que les fichiers Compose de DoDat n'installent pas. Chaque module reste désactivé et invisible tant que son URL **et** son secret ne sont pas tous deux renseignés.

| Variable | Défaut | Sens |
| --- | --- | --- |
| `ARCHFORGE_INTERNAL_URL` | Vide | URL interne d'ArchForge. |
| `ARCHFORGE_CONNECTOR_SECRET` | Vide | Secret partagé avec ArchForge. |
| `ARCHFORGE_CONNECTOR_TIMEOUT` | `30` secondes | Délai maximal des appels. |
| `DOAI_INTERNAL_URL` | Vide | URL interne de DoAI, sans chemin. |
| `DOAI_CONNECTOR_SECRET` | Vide | Secret partagé avec DoAI. |
| `DOAI_CONTEXT_MAX_BYTES` | `96000` | Taille maximale du contexte DAT transmis, bornée entre 1024 et 256000. |

`docker-compose.yml` relie `web` à un réseau interne par module : `dodat-archforge` (`ARCHFORGE_NETWORK_NAME`) et `dodat-doai` (`DOAI_NETWORK_NAME`). Le service du module doit rejoindre ce réseau. Démarrer le module avant de renseigner ses variables.

Sur la démo, les valeurs se placent dans `/opt/cintafactory/demo-secrets.env` sur le VPS, jamais dans Git. Le journal de déploiement indique si chaque module est activé.

## LikeC4

### Django

| Variable | Défaut |
| --- | --- |
| `LIKEC4_EDITOR_URL` | `http://likec4:4173` |
| `LIKEC4_EXPORT_URL` | Vide |
| `LIKEC4_EXPORT_TIMEOUT` | `60` secondes |
| `LIKEC4_EXPORT_ENABLED` | `1` |
| `LIKEC4_EXPORT_DELETE_OLD` | `1` |
| `LIKEC4_METADATA_TOKEN` | Valeur dev uniquement si debug, sinon vide |
| `LIKEC4_API_TOKEN` | Valeur dev uniquement si debug, sinon vide |

### Services Node

Variables des brokers : `LIKEC4_EDITOR_PORT`, `LIKEC4_EXPORT_HOST`, `LIKEC4_EXPORT_PORT`, `LIKEC4_EXPORT_TMP`, `LIKEC4_EXPORT_LOCAL_DIR`, `LIKEC4_EXPORT_VIEW`, `LIKEC4_RENDER_ENABLED`, `LIKEC4_RENDER_INPUT` et `LIKEC4_RENDER_OUTPUT`. `LIKEC4_RENDER_ENABLED=0` désactive les nouveaux rendus, en conservant lecture/édition des sources. Désactiver aussi `LIKEC4_EXPORT_ENABLED` côté Django pendant un incident.

`LIKEC4_API_TOKEN` doit correspondre entre Django et les deux brokers. `LIKEC4_METADATA_TOKEN` correspond seulement entre Django et exporter ; l'éditeur ne le reçoit plus. Les renderers hors réseau ne reçoivent aucun token ni clé de stockage.

Les renderers `likec4-codegen` et `likec4-png` utilisent `LIKEC4_RENDER_OPERATION` fixé par Compose et les volumes IPC privés. Les anciens overrides `LIKEC4_BIN`, `LIKEC4_VER`, `LIKEC4_PREVIEW_DIR` et versions de build ne s'appliquent plus aux services applicatifs. Le délai de rendu est borné à 120 secondes. `APP_UID`/`APP_GID` doivent correspondre au build, aux utilisateurs runtime et aux volumes temporaires.

Voir [LikeC4](../likec4/README.md) pour versions figées, limites, procédure de test et rétention/permissions des volumes. Docker Compose 2.20+ est requis.

## Configuration OAuth

### Fournisseurs disponibles et validation

Le parcours utilise Authorization Code et récupère l'identité via un endpoint UserInfo ou profil. Les tests locaux simulent les échanges HTTP ; ils ne valident pas l'acceptation des redirect URI ni le comportement d'un tenant réel.

### Variables communes

- OAUTH_HTTP_TIMEOUT, défaut 10 secondes ;
- OAUTH_ALLOW_EMAIL_LINKING, défaut activé ; contrôle l'association par adresse email ;
- ENDPOINT_RATE_LIMIT_PER_IP_PER_MINUTE, défaut 30 pour les endpoints sensibles.

Fournisseurs préconfigurés. Les boutons restent désactivés tant que client, secret et endpoints ne sont pas tous configurés :

| Fournisseur | Variables | Validation |
| --- | --- | --- |
| Google | GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET | Testé précédemment |
| Microsoft Entra ID | MICROSOFT_OAUTH_TENANT_ID, MICROSOFT_OAUTH_CLIENT_ID, MICROSOFT_OAUTH_CLIENT_SECRET | Échanges simulés ; pas de configuration réelle |
| Login with Amazon | AMAZON_OAUTH_CLIENT_ID, AMAZON_OAUTH_CLIENT_SECRET | Échanges simulés ; pas de configuration réelle |
| Okta | OKTA_OAUTH_DOMAIN, OKTA_OAUTH_CLIENT_ID, OKTA_OAUTH_CLIENT_SECRET, OKTA_OAUTH_TOKEN_AUTH_METHOD | Échanges simulés ; pas de configuration réelle |

AMAZON_OAUTH_* configure Login with Amazon pour les comptes Amazon grand public. Ce parcours ne configure pas AWS IAM Identity Center.

### Enregistrer une application fournisseur

Pour chaque fournisseur, enregistrer l'URL de callback publique exacte :

    https://<hôte>/accounts/oauth/<fournisseur>/callback/

Les identifiants de développement peuvent être configurés dans .env. En production, les fournir depuis le gestionnaire de secrets du déploiement. Ne jamais committer de secret.

- **Microsoft Entra ID** : créer une inscription d'application Web et accorder les scopes openid email profile. MICROSOFT_OAUTH_TENANT_ID=common autorise comptes personnels et comptes professionnels/scolaires. Utiliser organizations ou l'ID du tenant pour restreindre les connexions.
- **Amazon** : créer un profil de sécurité Login with Amazon, enregistrer la callback et autoriser les scopes profile et profile:user_id.
- **Okta** : créer une intégration OIDC de type Web Application avec Authorization Code. OKTA_OAUTH_DOMAIN doit être l'URL HTTPS de l'organisation, sans slash final ; le serveur d'autorisation configuré par défaut utilise /oauth2/default. OKTA_OAUTH_TOKEN_AUTH_METHOD vaut client_secret_basic par défaut. Le régler à client_secret_post si l'intégration Okta utilise cette méthode.

Compose transmet ces variables au service Django dans les fichiers production, dev et scaling. Après leur modification, recréer/redémarrer le service web.

### Comptes locaux et association

Microsoft, Amazon et Okta ne créent pas automatiquement de compte local. L'utilisateur doit déjà exister dans DoDat. À sa première connexion, l'application associe son identité à l'unique compte local dont l'adresse email correspond sans tenir compte de la casse, si OAUTH_ALLOW_EMAIL_LINKING=1.

Une revendication email_verified absente est acceptée pour cette association ; une valeur explicitement fausse est refusée. Une adresse absente, aucun compte correspondant, plusieurs comptes correspondants ou un compte désactivé font échouer la connexion. Un lien fournisseur déjà enregistré reste utilisable si son compte local est actif. Avec OAUTH_ALLOW_EMAIL_LINKING=0, seuls les liens OAuthAccount déjà enregistrés fonctionnent.

### Ajouter un fournisseur OAuth2/OIDC

Ajouter une entrée dans OAUTH_PROVIDERS, dans cintafactory/cintafactory/settings.py :

~~~python
"example": {
    "label": "Mon fournisseur",
    "client_id": os.getenv("EXAMPLE_OAUTH_CLIENT_ID", ""),
    "client_secret": os.getenv("EXAMPLE_OAUTH_CLIENT_SECRET", ""),
    "authorize_url": "https://idp.example.com/oauth/authorize",
    "token_url": "https://idp.example.com/oauth/token",
    "userinfo_url": "https://idp.example.com/oauth/userinfo",
    "scopes": ("openid", "email", "profile"),
    "extra_authorize_params": {},
    "userinfo_mapping": {
        "user_id": "sub",
        "email": "email",
        "email_verified": "email_verified",
        "first_name": "given_name",
        "last_name": "family_name",
        "full_name": "name",
    },
    "allow_user_creation": True,
    "token_endpoint_auth_method": "client_secret_post",
},
~~~

token_endpoint_auth_method accepte client_secret_post et client_secret_basic. Adapter les endpoints, scopes et userinfo_mapping à la documentation fournisseur. user_id doit être stable et présent. Ne pas activer la création automatique de comptes sans décision explicite sur le provisionnement.

### Tests et limites

Les tests OAuth remplacent les endpoints distants par des réponses simulées et vérifient les redirections, l'état, l'échange du code, le profil et l'association locale. Sans identifiants réels, aucune connexion à Microsoft, Amazon ou Okta ne peut être validée en direct. Après configuration, tester chaque callback en environnement non productif.

~~~bash
docker compose -f docker-compose.dev.yml exec -T web python manage.py test users.tests.OAuthProviderTests users.tests.OAuthServiceTests
~~~

Les jetons OAuth étant enregistrés par l'application, la base de données, les sauvegardes et les accès administratifs doivent être protégés en conséquence.

## Email et logs

SMTP : `EMAIL_BACKEND`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `EMAIL_USE_SSL`, `EMAIL_TIMEOUT`, `DEFAULT_FROM_EMAIL`, `SERVER_EMAIL`.

Logs : `DJANGO_LOG_LEVEL`, `DJANGO_LOG_DIR`, `DJANGO_LOG_MAX_BYTES`, `DJANGO_LOG_BACKUP_COUNT`, `DJANGO_LOG_TO_STDOUT`, `LOG_CRITICAL_WEBHOOK`.

Ne pas écrire secrets, jetons OAuth, contenu de pièces jointes ou PII non nécessaire dans logs/webhooks.

## Jobs asynchrones

Code reconnaît trois modes : `inline`, `thread`, `external`. Backoffs par défaut :

- LikeC4 : 5 s, 20 s ;
- draw.io : 5 s, 20 s ;
- PDF : 10 s, 30 s, 120 s.

`ASYNC_JOBS_RUNNER_MODE` et réglages `ASYNC_JOBS_*_BACKOFF_SECONDS` sont consultés comme réglages Django, mais ne sont pas déclarés dans `settings.py`. Une variable d'environnement seule — même présente dans Compose — ne crée pas ce réglage. État actuel : fallback `thread`, sauf surcharge Django explicite. Corriger ce mapping avant de compter sur mode `external` en production.

## Fichiers `conf/`

Créés automatiquement sous `cintafactory/conf/` si absents :

| Fichier | Rôle | Défaut notable |
| --- | --- | --- |
| `admin.json` | Segment URL admin | UUID statique par défaut ; à changer. |
| `limit.json` | Limites app/API | 500/IP/min app, 50/utilisateur/min app, 1000/IP/min API. |
| `upload.json` | Limite générique upload | 200 MB/fichier. |
| `external_notifications.json` | Backends notifications | Liste vide. |
| `dat_viewflow_template.json` | Disposition du graphe DAT | Modèle intégré. |
| `section_blueprints.json` | Structure des sections | Copie du blueprint versionné. |

Ces fichiers sont runtime. Monter volume persistant si modifications doivent survivre aux conteneurs. URL admin masquée n'est pas une barrière de sécurité : authentification et permissions restent obligatoires.

Les anciens fichiers `conf/theming/active.json` et `conf/theming/base/tokens.json`, s'ils existent déjà, ne sont plus générés ni chargés. Configurer un thème de déploiement avec `DODAT_THEME_DIR`; voir [Intégrer un thème d'entreprise](./ThemeIntegration.md).

Le sélecteur optionnel `conf/workflows.json` et ses définitions sont ajoutés par l’exploitant. Voir [Workflows d’approbation DAT](#workflows-dapprobation-dat).

## Checklist production

- `DJANGO_DEBUG=0`.
- Modes stricts activés.
- Hôtes/origines exacts, HTTPS uniquement.
- Clés uniques, fortes, stockées hors dépôt.
- Secrets partagés cohérents entre services.
- DB non exposée publiquement ; compte applicatif minimal.
- URLs publiques différentes des noms Docker internes.
- `conf/` persistant, sauvegardé et permissions fichier minimales.
- Liveness, readiness, métriques, logs et alertes vérifiés.
- Valeurs factices `replace-*` absentes.
