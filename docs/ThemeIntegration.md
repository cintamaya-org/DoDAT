# Intégrer un thème d'entreprise

DoDat peut utiliser un thème fourni par l'entreprise sans modifier ses sources. Un déploiement utilise un seul bundle. Le thème ajuste l'apparence; les templates Django et les comportements DoDat restent ceux du produit.

## Construire une image personnalisée

Conserver le bundle dans le dépôt ou le pipeline de déploiement de l'entreprise, séparé du dépôt DoDat. Construire une image dérivée de l'image DoDat versionnée :

```dockerfile
FROM <image-dodat-versionnee>
COPY ./theme/ /opt/dodat-theme/
ENV DODAT_THEME_DIR=/opt/dodat-theme
```

Le conteneur web valide le bundle avec `python manage.py check_theme`, puis collecte `theme.css` et ses ressources comme fichiers statiques. Reconstruire l'image quand le thème ou la version amont de DoDat change. L'interface LikeC4 charge les mêmes styles depuis le domaine DoDat; elle n'a pas besoin d'une image distincte. L'éditeur draw.io garde son thème séparé.

Dans la configuration Compose de l'entreprise, faire pointer le service `web` vers l'image dérivée plutôt que vers le build direct des sources DoDat. Conserver le service LikeC4 standard : son interface récupère `theme.css` et `/theme/tokens.css` depuis DoDat.

## Format du bundle

```text
theme/
├── manifest.json
├── tokens.json
├── theme.css              # facultatif
└── assets/                 # facultatif: logo, favicon, fontes, etc.
```

`manifest.json` identifie le bundle et peut remplacer le logo, le favicon et le libellé de marque :

```json
{
  "schema_version": 1,
  "id": "example-company",
  "name": "Example Company Design System",
  "brand": {
    "label": "Example",
    "logo": "assets/logo.svg",
    "mark": "assets/mark.svg",
    "favicon": "assets/favicon.svg"
  }
}
```

`logo`, `mark` et `favicon` sont facultatifs. `mark` sert au pictogramme carré de la navigation; si absent, DoDat réutilise `logo`. Les chemins doivent être relatifs au bundle. DoDat refuse les chemins qui en sortent ou qui pointent vers des fichiers absents.

`tokens.json` mappe les tokens du design system de l'entreprise vers l'API sémantique de DoDat :

```json
{
  "schema_version": 1,
  "tokens": {
    "color.canvas": "#f8fafc",
    "color.surface": "#ffffff",
    "color.text": "#152033",
    "color.brand.600": "#2459a6",
    "color.success": "#147d64",
    "font.family": "Example Sans, sans-serif",
    "radius.control": "6px"
  }
}
```

Tokens pris en charge :

- Couleurs : `color.canvas`, `surface`, `surface-subtle`, `text`, `text-secondary`, `text-muted`, `text-faint`, `border`, `border-subtle`; `color.brand.50`, `.100`, `.300`, `.500`, `.600`, `.700`, `.800`; états `success`, `warning`, `danger`, `info` avec variantes `-strong`, `-bg` et `-text` lorsqu'elles existent; statuts `todo`, `in-progress`, `review`, `reserve`, `refused`, `validated` avec variantes `-tint` et `-text`; `color.status.foreground`.
- Typographie : `font.family`, `font.mono`, `font.size.base`, `font.weight.heading`.
- Géométrie : `space.1`, `.2`, `.3`, `.4`, `.5`, `.6`, `.8`; `radius.control`, `.navigation`, `.card`, `.pill`; `layout.sidebar.width`, `layout.sidebar.mobile-width`, `layout.topbar.height`.
- Effets : `shadow.card`, `shadow.popover`, `focus.ring`.

Les valeurs sont de simples valeurs CSS, sans déclarations ni blocs. Pour les règles qui ne se réduisent pas à un token, placer du CSS dans `theme.css`. Cette feuille est chargée après les styles d'application; elle peut utiliser les variables `--dodat-*`. Les ressources relatives, comme `url("./assets/example.woff2")`, sont collectées sous `/static/dodat-theme/`.

Quand un bundle est actif, DoDat ne charge plus Google Fonts. Déclarer les polices d'entreprise localement dans `theme.css` avec les fichiers de `assets/`.

Le endpoint `/theme/tokens.css` expose les variables générées à partir de `tokens.json`. DoDat charge aussi `theme.css` dans les pages Django et l'interface LikeC4. Les ressources et noms de marque absents du bundle gardent les valeurs DoDat par défaut.

## Validation et limites

- `python manage.py check_theme` vérifie le manifeste, la version de schéma, les tokens, les valeurs CSS et les chemins d'assets. La commande s'exécute aussi au démarrage avant `collectstatic`.
- Changer `DODAT_THEME_DIR` ou le bundle exige de reconstruire et redéployer l'image. Il n'y a pas de sélection à chaud dans l'administration.
- Le thème CSS peut adapter le chrome de l'éditeur LikeC4. Le viewer du diagramme reste isolé dans son iframe sandboxé; son contenu ne peut pas être re-stylé par la feuille de l'application.
- draw.io est un service séparé et ne reçoit pas les styles DoDat.
