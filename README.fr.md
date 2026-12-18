# Lootwarden

**Réserves SR+, roster et suivi du butin pour les raids WoW, compatible Gargul.** (Anciennement *Raid SR+*.)

> 🇬🇧 [English documentation](README.md) · L'interface existe en français et en anglais (`LANGUAGE=fr` ou `en`).

Application web de guilde pour **World of Warcraft: Forever** : raids, rosters et réserves **SR+** (soft
reserve avec bonus de chance cumulatif), compatible avec l'addon [Gargul](https://github.com/papa-smurf/Gargul).

Un outil libre (licence MIT) créé par la guilde **[Le Refuge](https://lerefuge.raukorim.fr)**. Si vous
l'installez pour votre guilde, un mot ou un lien vers nous fait toujours plaisir.

- [Le SR+, c'est quoi ?](#le-sr-cest-quoi-)
- [Comment ça marche](#comment-ça-marche) : [joueur](#côté-joueur), [officier](#côté-officier), [bonus](#le-calcul-du-bonus), [Gargul](#avec-gargul)
- [Les règles réglables](#les-règles-réglables)
- [Installation](#installation-docker) et [configuration](#configuration)
- [Annonces Discord](#annonces-discord), [sécurité](#sécurité), [cookies et données](#cookies-et-données-personnelles)
- [Développement](#développement), [limites connues](#limites-connues), [licence](#licence)

## Le SR+, c'est quoi ?

En **soft reserve** (SR), chaque joueur désigne avant le raid les objets qu'il veut : il pose ses **jetons**
sur la table de butin. Quand un objet tombe, seuls ceux qui l'ont réservé lancent les dés. Si personne ne
l'avait réservé, il part en jet libre.

Le **« + »** récompense la persévérance : un joueur qui réserve le même objet raid après raid sans l'obtenir
gagne un **bonus sur son jet**, qui grandit à chaque tentative et retombe à zéro le jour où il gagne l'objet.
Celui qui vient depuis deux mois pour la même épée finit par passer devant celui qui vient pour la première fois.

Il n'existe pas de règle officielle du SR+ : chaque guilde a les siennes. Ici, **tout se règle**, et le
réglage par défaut est un bonus exponentiel : +5, +10, +20, +40, puis +80 au plus.

## Comment ça marche

### Côté joueur

1. **Se connecter avec Discord.** Le site vérifie que vous êtes sur le serveur de la guilde ; votre rang
   (membre, officier, administrateur) suit vos rôles Discord.
2. **Déclarer ses personnages.** Tapez le nom : le site le cherche dans l'armurerie du jeu et remplit la
   classe. Sans armurerie, la saisie se fait à la main.
3. **S'inscrire à un raid** avec un personnage et un rôle (tank, soigneur, DPS mêlée ou distance).
4. **Poser ses jetons** sur la table de butin du raid, rangée par boss. Le site affiche pour chaque objet le
   bonus que vous y avez déjà, et qui d'autre le réserve si la guilde a choisi de le montrer.
5. **Modifier ses réserves** tant que le raid est ouvert. À l'heure de fermeture, elles se verrouillent.
6. **Suivre son bonus** d'un raid à l'autre, et retrouver tout le butin distribué dans l'historique.

Le site se souvient pour le joueur : l'accueil liste ses bonus en cours et ce qu'ils deviendraient au prochain
échec ; la page du raid rappelle ses réserves du dernier raid et les reprend en un clic (sans l'objet déjà
obtenu), prévient quand un objet à bonus n'est pas réservé, et propose le personnage et le rôle de sa dernière
inscription. Une fois le raid terminé, elle dit ce qu'il a changé : objet obtenu, ou bonus passé de +5 à +10.
Le bot Discord fait les mêmes rappels.

### Côté officier

1. **Créer le raid** : instance, date, heure de fermeture des réserves. La table de butin de l'instance est
   lue sur [ForeverDB](https://foreverdb.net) en tâche de fond, et se complète ou se corrige à la main.
2. **Composer le roster** : classer chaque inscrit (pris, remplaçant, non pris), ajouter un joueur invité sans compte
   Discord, puis **boucler le roster** : il est annoncé sur Discord, les joueurs ne s'inscrivent plus eux-mêmes, et un
   non pris garde son bonus tel quel. Des **réserves fermes** retirent un objet du SR (objet promis à un tank, à la banque de guilde…).
   Deux aides : le **décompte d'équité** (combien de fois chacun a été pris, remplaçant, non pris) et une
   **proposition de roster** par rôle, que l'officier corrige avant d'enregistrer. Les joueurs annoncent leurs
   **absences** par période (page Absences) : ils sont notés absents des raids qui tombent dedans.
   Autour des raids : un **calendrier** (avec flux d'agenda personnel), une **fiche par joueur** (assiduité, butin,
   bonus), des **listes de souhaits** (★ dans les tables de butin), un **tableau de bord** pour les officiers et un
   **bilan** publié à la fin de chaque raid, sur le site et sur Discord.
3. **Verrouiller** : les réserves et les règles du raid sont figées à cet instant.
4. **Exporter vers Gargul** : un clic produit la chaîne à coller dans l'addon.
5. **Attribuer en direct** : la page « Raid en direct » liste, pour chaque objet, ceux qui l'ont réservé avec
   leur bonus exact. On saisit les jets, le total (jet + bonus) désigne le gagnant, l'attribution est notée.
6. **Terminer le raid** : les présences sont pointées, les bonus du raid suivant en découlent.

La page du raid ouvre, pour les officiers, sur un **panneau de pilotage** : inscrits, jetons posés, joueurs sans
réserve (un clic sur un nom permet de réserver à leur place), et les seuls gestes de l'étape en cours.

D'une semaine sur l'autre, un raid se **duplique** en un clic, depuis « Créer un raid ». La page *Administration* réunit le reste :
règles, bonus en cours et corrections à la main (pour reprendre un ancien tableau), membres et rangs,
transfert d'un personnage, compte bloqué, état de la configuration, tests des connexions, journal des actions.

### Le calcul du bonus

Le bonus se compte **par objet**, pour un personnage (ou pour le joueur, tous personnages confondus, selon la
règle choisie). Le site ne stocke pas de compteur : il **rejoue l'historique** des raids terminés, ce qui
permet de corriger une erreur passée sans rien casser. Pour un objet donné, chaque raid donne une issue :

| Ce qui s'est passé | Effet sur la série |
|---|---|
| Objet réservé, pas obtenu | la série avance d'un cran |
| Objet obtenu | la série retombe à zéro |
| Présent, mais réserve posée ailleurs | remise à zéro, ou série conservée, selon la règle |
| Absent du raid | toléré un certain nombre de fois de suite, puis remise à zéro |
| Correction d'un officier | la série est fixée à la valeur saisie |

Le bonus se déduit ensuite de la longueur `n` de la série :

| Formule | Calcul | Avec les valeurs par défaut |
|---|---|---|
| Exponentielle | `base × raison^(n−1)` | 5, 10, 20, 40, 80 |
| Linéaire | `incrément × n` | 10, 20, 30, 40… |
| Par paliers | la liste saisie par la guilde, le dernier palier se répète | 5, 10, 20, 40, 80 |

Un **plafond** borne le tout (80 par défaut). La page des règles contient un **simulateur** qui montre le
bonus raid par raid avant d'enregistrer.

Exemple : Alice réserve l'Épée trois raids de suite sans l'obtenir. Au quatrième, elle lance les dés avec
+20 (5, puis 10, puis 20). Elle fait 61, Bob fait 75 sans bonus : 81 contre 75, l'Épée est pour Alice, et sa
série sur cet objet repart de zéro.

### Avec Gargul

Gargul ne connaît qu'un bonus **par joueur**, pas par objet. L'export remplit donc ce bonus quand toutes les
réserves du joueur portent la même valeur, et écrit toujours le détail par objet dans la note de la réserve.
Quand un joueur a des bonus différents selon l'objet, la page « Raid en direct » fait foi.

Dans le jeu : ouvrir la fenêtre des réserves de Gargul (`/gl sr`), choisir l'import, coller la chaîne copiée
depuis la page du raid.

Après le raid, le chemin inverse : l'export de butin de Gargul (`/gl export`) se colle dans « Importer le butin de
Gargul » sur la page du raid. Tous ses formats sont lus (That's My BiS, DFT, personnalisé, JSON) ; un aperçu montre
ce qui sera enregistré et se corrige ligne par ligne (gagnant, type, objet à ignorer). Recoller le même export ne crée
pas de doublon.

### Sans réserve : MS > OS +1

La première règle, « Comment le butin est attribué », bascule la guilde (ou un seul raid, par ses règles propres) en
**MS > OS +1** : personne ne réserve, la spé principale passe avant la spé secondaire, et un joueur déjà servi en spé
principale ce soir-là porte un « +1 » qui le fait passer après les autres. Le site tient le compteur et garde tout le
suivi (attributions, présences, bilan, tableau de bord). Les bonus SR+ déjà acquis ne bougent pas pendant ces raids.

## Les règles réglables

Les règles se règlent pour la guilde (page *Règles*) et peuvent être changées pour un seul raid. Un raid
verrouillé garde celles qu'il avait à ce moment-là.

| Réglage | Ce qu'il décide |
|---|---|
| Jetons par raid | combien d'objets chacun peut réserver |
| Jetons sur un même objet | doublons autorisés ou non, et leur effet (bonus doublé, deux jets, simple étiquette) |
| Joueurs par objet | combien de personnages au plus sur un objet |
| Objets de classe | un objet limité à certaines classes ne se réserve que par elles |
| Un personnage par joueur | empêcher de venir avec deux personnages au même raid |
| Visibilité | réserves visibles par tous, masquées jusqu'au verrouillage, ou réservées aux officiers |
| Formule, base, raison, incrément, paliers, plafond | la forme du bonus |
| Application du bonus | ajouté au jet de 1 à 100, ou plage décalée (+40 : jet de 41 à 140) |
| Déclencheur | la série avance à chaque raid, ou seulement quand l'objet est tombé |
| Changement de réserve | remise à zéro, ou série conservée pour plus tard |
| Absences tolérées, banc | ce qui casse une série, et si le banc compte comme une présence |
| Portée | bonus propre au personnage, ou partagé entre les personnages du joueur |

## Installation (Docker)

```sh
curl -fsSL https://github.com/raukorim-bot/lootwarden/releases/latest/download/install.sh | sh
cd lootwarden
nano .env               # PUBLIC_URL, GUILD_NAME, LANGUAGE=fr, les clés Discord
docker compose up -d
```

L'installateur télécharge `docker-compose.yml` et un `.env` commenté, et crée les deux secrets (`SECRET_KEY`,
`POSTGRES_PASSWORD`). Depuis les sources : `git clone`, `cp .env.example .env`, puis `docker compose up -d --build`.

L'application écoute sur `127.0.0.1:8097` (réglable par `APP_BIND` et `APP_PORT`) ; placez-la derrière un
serveur web en HTTPS. Un exemple pour nginx est fourni dans [`deploy/`](deploy/nginx-raid.raukorim.fr.conf).
La base Postgres tourne dans un second conteneur et n'est pas exposée.

## Configuration

Tout se règle dans le fichier `.env` (modèle commenté : [`.env.example`](.env.example)), puis en relançant
le conteneur. La page *Administration* indique ce qui est prêt et ce qui manque.

| Service | Où créer les clés | Variables |
|---|---|---|
| Discord (connexion) | <https://discord.com/developers/applications> — redirection `PUBLIC_URL/auth/callback` | `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`, `DISCORD_GUILD_ID`, `DISCORD_OFFICER_ROLE_IDS`, `DISCORD_RAIDER_ROLE_IDS`, `ADMIN_DISCORD_IDS` |
| Discord (annonces) | Paramètres du salon, Intégrations, Webhooks | `DISCORD_WEBHOOK_URL`, `REMINDER_HOURS` |
| Battle.net | <https://develop.battle.net> | `BLIZZARD_CLIENT_ID`, `BLIZZARD_CLIENT_SECRET` |
| Discord (bot) | même application, onglets Bot et General Information | `DISCORD_BOT_TOKEN`, `DISCORD_PUBLIC_KEY`, `DISCORD_CHANNEL_ID` |
| ForeverDB | <https://foreverdb.net/developers> | `FOREVERDB_API_KEY`, `FOREVERDB_DEVELOPER_ID`, `FOREVERDB_LANG` |

Seul Discord est indispensable. Sans clé Battle.net ou ForeverDB, l'application fonctionne en saisie
manuelle (personnages et butin).

## Annonces Discord

Avec un webhook, le site annonce dans un salon : le raid créé, un rappel avant la fermeture des réserves
(une seule fois par raid, en mentionnant les inscrits qui n'ont rien réservé), le verrouillage, et le butin
du raid terminé. Un officier peut renvoyer le rappel depuis la page du raid. C'est la version simple ;
le bot ci-dessous la remplace quand il est configuré.

### Le bot : s'inscrire et réserver depuis Discord

Avec un bot, l'annonce d'un raid devient un message à boutons, tenu à jour à chaque inscription :
**S'inscrire**, **Absent**, **Réserver**, **Mes réserves**. Les réponses du bot ne sont visibles que du joueur.

| Commande | Ce qu'elle fait |
|---|---|
| `/raids` | les prochains raids, où le joueur en est, et le bouton de sa prochaine étape |
| `/inscription`, `/absent` | s'inscrire (personnage et rôle au choix) ou se déclarer absent |
| `/reserve objet:` | poser un jeton : on tape quelques lettres, Discord propose les objets avec le boss et le bonus |
| `/mes-reserves` | voir ses jetons et en retirer |
| `/bonus` | ses bonus de chance en cours |
| `/personnage nom:` | ajouter un personnage (cherché dans l'armurerie) |
| `/gestion` | officiers : état du raid, joueurs sans réserve, verrouiller ou rouvrir, envoyer le rappel |
| `/aide` | le fonctionnement en cinq lignes |

Un joueur qui n'a jamais ouvert le site clique sur **S'inscrire** : le bot lui demande le nom de son personnage
(et sa classe si l'armurerie ne le connaît pas), le crée et l'inscrit dans la foulée.

Les règles sont les mêmes que sur le site, puisque c'est le même code : une réserve posée dans Discord
apparaît aussitôt sur le site, et inversement. Le rappel avant la fermeture part en message privé, avec un
lien vers le site et un lien vers l'annonce (les commandes du bot ne marchent pas en message privé).

Mise en place, dans l'application Discord déjà créée pour la connexion :

1. Onglet **Bot** : « Reset Token », à mettre dans `DISCORD_BOT_TOKEN`.
2. Onglet **General Information** : « Public Key », à mettre dans `DISCORD_PUBLIC_KEY`.
3. Relancer le conteneur. Les salons d'annonce se cochent ensuite sur le site (page Règles, « Salons Discord des
   annonces ») : le bot y liste les salons du serveur où il peut écrire, un officier coche ceux qui servent et
   choisit celui par défaut ; chaque raid choisit le sien à sa création, et son annonce, ses rappels et son bilan
   y sont publiés. `DISCORD_CHANNEL_ID` (un identifiant, ou plusieurs séparés par des virgules) reste lu tant que
   rien n'est coché sur le site.
4. **Interactions Endpoint URL** (même onglet) : `PUBLIC_URL/discord/interactions`. Discord vérifie l'adresse
   au moment d'enregistrer : le site doit déjà tourner avec la clé publique.
5. Inviter le bot sur le serveur (onglet **OAuth2**, « URL Generator » : cocher `bot` et
   `applications.commands`, permissions « Voir le salon », « Envoyer des messages », « Intégrer des liens »).
   Il faut le droit « Gérer le serveur ».

Aucun programme de plus à faire tourner : Discord envoie chaque clic au site, qui vérifie sa signature.

## Sécurité

- **Démarrage refusé** si la configuration est dangereuse : `DEV_LOGIN=true` avec une adresse publique,
  `SECRET_KEY` de moins de 32 caractères, ou cookie non sécurisé sur une adresse publique.
- **Connexion fermée par défaut** : sans `DISCORD_GUILD_ID`, personne ne peut se connecter
  (`DISCORD_OPEN_LOGIN=true` pour l'ouvrir à tout compte Discord).
- **Session de 7 jours** (`SESSION_DAYS`) : passé ce délai, Discord est redemandé et les rangs sont relus.
  Pour couper un accès tout de suite, passer le compte en « Bloqué ».
- **Anti-robots** : un script de la page demande un cookie de sécurité signé (`sr_verif`, 30 jours), exigé
  pour entamer une connexion. Un programme qui n'exécute pas le JavaScript ne passe pas (`ANTIBOT=false`
  pour couper). Le `robots.txt` n'ouvre aux moteurs que l'accueil et la page d'information.
- Chaque formulaire porte un jeton anti-CSRF ; les pages ne sont jamais mises en cache ; aucun script tiers
  n'est chargé par défaut (`FOREVERDB_TOOLTIPS=true` remplace les fiches d'objet du site par les infobulles
  de foreverdb.net, un script exécuté dans les pages du site).
- Le conteneur tourne sans privilège, en lecture seule.
- L'armurerie ne prouve pas qu'un personnage appartient au joueur qui le déclare : en cas de litige, un
  administrateur transfère le personnage.

## Cookies et données personnelles

Le site dépose deux cookies, tous deux strictement nécessaires, donc sans bandeau de consentement :

| Cookie | Rôle | Durée |
|---|---|---|
| `sr_verif` | cookie de sécurité : prouve qu'un navigateur lit la page, écarte les robots. Ne contient qu'une date et une signature, rien qui identifie le visiteur | 30 jours |
| `srplus` | session : garde le joueur connecté et protège les formulaires | 7 jours (`SESSION_DAYS`) |

La page `/confidentialite`, liée en bas de chaque page, l'explique aux visiteurs, avec les données
enregistrées (compte Discord, personnages, activité de raid) et la marche à suivre pour les faire effacer.
Trois variables facultatives la complètent : `LEGAL_CONTACT` (à qui écrire), `LEGAL_OWNER` (qui répond du
site) et `LEGAL_HOST` (l'hébergeur). Si vous installez l'outil pour votre guilde, vous répondez de ces
informations : relisez la page.

Les polices sont chargées depuis Google Fonts, qui reçoit l'adresse IP du visiteur ; la page le signale.

## Développement

```sh
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
DEV_LOGIN=true SECRET_KEY=dev .venv/bin/uvicorn app.main:app --reload
.venv/bin/pytest -q && .venv/bin/ruff check app tests
```

Pile : FastAPI, SQLAlchemy, Postgres, gabarits Jinja, CSS et JavaScript sans dépendance. La suite tourne sur
SQLite en mémoire ; `TEST_DATABASE_URL=postgresql+psycopg://…` la rejoue sur un Postgres jetable (toutes les
tables y sont effacées).

`DEV_LOGIN=true` ajoute une connexion de test sans Discord : à ne jamais activer en production.

## Limites connues

- **Butin ForeverDB** : la synchronisation lit le butin complet de chaque instance, boss par boss
  (`/dungeons/{id}?loot=full`), toutes les `LOOT_SYNC_HOURS` heures. Un objet vu en jeu par les joueurs de
  ForeverDB est repris dès la qualité `FOREVERDB_MIN_QUALITY` (rare par défaut). Tant qu'un raid n'a pas été
  ouvert, ForeverDB ne connaît que les données de Classic, non confirmées et parfois fausses : seuls les
  épiques en sont repris (`FOREVERDB_CLASSIC_MIN_QUALITY`), et la page de l'instance le signale. Un objet que
  ForeverDB cesse de publier est retiré, sauf s'il a été saisi à la main ou réservé. Un objet qu'un officier
  retire de la table n'y revient pas à la synchronisation suivante (il se remet depuis le bas de la page). Une instance absente de
  leur base est réessayée à chaque passage ; en attendant, un officier ajoute les objets par leur numéro.
  Les objets que le jeu cache encore n'ont pas de nom : il se saisit à la main.
- L'API Battle.net de WoW: Forever n'est pas documentée par Blizzard : la lecture de l'armurerie est écrite
  de façon tolérante, et n'a pas encore été confrontée à un vrai personnage.
- Le schéma de la base est créé au démarrage ; il n'y a pas encore de migrations.

## Licence

[MIT](LICENSE) — libre d'usage, de modification et de redistribution, en conservant la mention de copyright.

Données d'objets : [Data from ForeverDB.net](https://foreverdb.net).
