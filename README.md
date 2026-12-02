# Raid SR+

Application web de guilde pour **World of Warcraft: Forever** : raids, rosters et réserves SR+ (soft reserve
avec bonus de chance cumulatif), compatible avec l'addon [Gargul](https://github.com/papa-smurf/Gargul).

## Ce que fait l'application

- **Connexion Discord** ; les rangs (membre, officier, administrateur) suivent les rôles du serveur Discord.
- **Personnages** cherchés dans l'armurerie (API Battle.net), ou saisis à la main.
- **Raids et rosters** : inscriptions, rôles, banc, présences.
- **Tables de butin** synchronisées en tâche de fond depuis [ForeverDB](https://foreverdb.net), complétées à la main.
- **Réserves à plusieurs jetons**, doublons sur un même objet si la guilde les autorise, réserves fermes.
- **Bonus de chance** par personnage et par objet : exponentiel, linéaire ou par paliers, avec plafond.
  Il monte à chaque raid où l'objet est réservé sans être obtenu, et retombe à zéro quand il est gagné.
- **Export Gargul** en un clic, et page « Raid en direct » pour attribuer le butin avec le bonus exact.
- **Historique** de toutes les attributions.
- **Annonces Discord** par webhook : raid créé, rappel avant la fermeture des réserves (les inscrits sans
  réserve sont mentionnés, une seule fois par raid), réserves verrouillées, butin du raid terminé.
- **Administration** réunie sur une page : règles, bonus en cours et corrections à la main (reprise d'un ancien
  tableau), membres et rangs, joueurs invités sans compte Discord, transfert de personnage, compte bloqué,
  duplication d'un raid d'une semaine sur l'autre, état de la configuration, tests des connexions et journal
  des actions.

Toutes les règles sont réglables par la guilde (page *Règles*, avec simulateur) et par raid. Un raid
verrouillé garde les règles qu'il avait à ce moment-là.

## Le SR+ en deux mots

Chaque joueur pose ses jetons sur des objets avant le raid. Quand un objet tombe, seuls ceux qui l'ont
réservé lancent les dés. Avec le « + », un joueur qui réserve le même objet raid après raid sans l'obtenir
gagne un bonus sur son jet. Formule par défaut : `bonus = 5 × 2^(n−1)`, plafonné à 80
(5, 10, 20, 40, 80 après 1 à 5 raids).

### Compatibilité Gargul

Gargul ne connaît qu'un bonus **par joueur**, pas par objet. L'export remplit donc ce bonus quand toutes les
réserves du joueur portent la même valeur, et écrit toujours le détail par objet dans la note de la réserve.
La page « Raid en direct » reste la référence quand un joueur a des bonus différents selon l'objet.

## Installation (Docker)

```sh
cp .env.example .env      # puis remplir SECRET_KEY, POSTGRES_PASSWORD et les clés ci-dessous
docker compose up -d --build
```

L'application écoute sur `127.0.0.1:8097` (réglable par `APP_BIND` et `APP_PORT`). Un exemple de
configuration nginx est fourni dans [`deploy/`](deploy/nginx-raid.raukorim.fr.conf).

| Service | Où créer les clés | Variables |
|---|---|---|
| Discord | <https://discord.com/developers/applications> — redirection `PUBLIC_URL/auth/callback` | `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`, `DISCORD_GUILD_ID`, `DISCORD_OFFICER_ROLE_IDS`, `ADMIN_DISCORD_IDS` |
| Battle.net | <https://develop.battle.net> | `BLIZZARD_CLIENT_ID`, `BLIZZARD_CLIENT_SECRET` |
| ForeverDB | <https://foreverdb.net/developers> | `FOREVERDB_API_KEY` |

Sans clé Battle.net ou ForeverDB, l'application fonctionne en saisie manuelle (personnages et butin).

## Développement

```sh
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
DEV_LOGIN=true SECRET_KEY=dev .venv/bin/uvicorn app.main:app --reload
.venv/bin/pytest -q && .venv/bin/ruff check app tests
```

La suite tourne sur SQLite en mémoire ; `TEST_DATABASE_URL=postgresql+psycopg://…` la rejoue sur un Postgres
jetable (toutes les tables y sont effacées).

`DEV_LOGIN=true` ajoute une connexion de test sans Discord : à ne jamais activer en production.

## Sécurité

- **Démarrage refusé** si la configuration est dangereuse : `DEV_LOGIN=true` avec une adresse publique,
  `SECRET_KEY` de moins de 32 caractères, ou cookie non sécurisé sur une adresse publique.
- **Connexion fermée par défaut** : sans `DISCORD_GUILD_ID`, personne ne peut se connecter
  (`DISCORD_OPEN_LOGIN=true` pour l'ouvrir à tout compte Discord).
- **Session de 7 jours** (`SESSION_DAYS`) : passé ce délai, Discord est redemandé et les rangs sont relus.
  Pour couper un accès tout de suite, passer le compte en « Bloqué ».
- **Anti-robots** : un script de la page demande un cookie de sécurité signé (`sr_verif`, 30 jours), exigé
  pour entamer une connexion. Un programme qui n'exécute pas le JavaScript ne passe pas (`ANTIBOT=false`
  pour couper). Le `robots.txt` n'ouvre que la page d'accueil aux moteurs.
- Chaque formulaire porte un jeton anti-CSRF ; les pages ne sont jamais mises en cache ; aucun script tiers
  n'est chargé par défaut (`FOREVERDB_TOOLTIPS=true` active les infobulles de foreverdb.net, un script
  exécuté dans les pages du site).
- Le conteneur tourne sans privilège, en lecture seule ; la base n'est pas exposée hors du réseau Docker.
- L'armurerie ne prouve pas qu'un personnage appartient au joueur qui le déclare : en cas de litige, un
  administrateur transfère le personnage.

## Limites connues

- L'API Battle.net de WoW: Forever n'est pas documentée par Blizzard, et la forme exacte des réponses de
  l'API ForeverDB non plus : ces deux lectures sont écrites de façon tolérante mais n'ont pas encore été
  confrontées à de vraies clés.
- Le schéma de la base est créé au démarrage ; il n'y a pas encore de migrations.

Données d'objets : [Data from ForeverDB.net](https://foreverdb.net).
