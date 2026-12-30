# Discord: sign-in, announcements and the bot

One Discord application does everything. Create it at <https://discord.com/developers/applications>
(*New Application*).

## 1. Sign-in (required)

1. Tab **OAuth2** → copy the *Client ID* and reset/copy the *Client Secret* into `DISCORD_CLIENT_ID` and
   `DISCORD_CLIENT_SECRET`.
2. Same tab, *Redirects*: add `PUBLIC_URL/auth/callback` (for example
   `https://raid.example.org/auth/callback`).
3. `DISCORD_GUILD_ID`: your server's ID (enable *Developer Mode* in Discord → right-click the server →
   *Copy Server ID*). Only members of that server can sign in.
4. `ADMIN_DISCORD_IDS`: your own user ID, so you are an administrator at first sign-in.
5. Optional: `DISCORD_OFFICER_ROLE_IDS` (roles that make someone an officer) and `DISCORD_RAIDER_ROLE_IDS`
   (roles required to sign up for raids). Ranks are re-read at each Discord sign-in.

Restart the app and sign in.

## 2. Plain announcements (webhook)

Channel settings → *Integrations* → *Webhooks* → *New Webhook* → copy its URL into `DISCORD_WEBHOOK_URL`.

The site then posts in that channel: a new raid, one reminder before reserves close (mentioning players who
have not reserved), the lock, the finalized roster and the raid summary. An officer can resend the reminder
from the raid page.

## 3. The bot (recommended)

With the bot, the raid announcement becomes a live message with buttons, and players can do everything from
Discord. There is nothing more to run: Discord sends each click to your website, which checks its signature.

1. Tab **Bot** → *Reset Token* → `DISCORD_BOT_TOKEN`.
2. Tab **General Information** → *Public Key* → `DISCORD_PUBLIC_KEY`.
3. Optional — `DISCORD_CHANNEL_ID`: the announcements channel (right-click the channel → *Copy Channel ID*).
   You can leave it empty and tick the channels on the website instead: see
   [Announcement channels](#announcement-channels).
4. Restart the app (`docker compose up -d`).
5. Tab **General Information** → *Interactions Endpoint URL*: `PUBLIC_URL/discord/interactions` → *Save*.
   Discord tests the address when you save: the site must already be running with the public key.
6. Invite the bot: tab **OAuth2** → *URL Generator* → scopes `bot` and `applications.commands`; bot
   permissions *View Channels*, *Send Messages*, *Embed Links*. Open the generated URL and pick your server
   (you need *Manage Server* there). If the announcements channel is private, give the bot access to it.
7. On the website: **Admin** → *Register the bot commands*.

The Admin page turns green for *Discord bot (commands and buttons)* when everything is in place. At start-up the bot also uploads the
class and specialization icons as application emojis (fetched from Blizzard's image server).

### Announcement channels

You do not have to list the channels by hand: the bot reads the channels of your server (`DISCORD_GUILD_ID`) and
works out where it may post (*View Channel*, *Send Messages*, *Embed Links*).

- On the website, **Admin** → *Rules* → *Discord announcement channels*: tick the channels that receive raid
  announcements (one per roster, for example) and mark one as **default**. Any officer can do it; nothing to
  restart.
- A channel is missing from the list? Give the bot access to it in Discord, then click *Read the channels from
  Discord again* (the list is otherwise kept for ten minutes).
- With two channels or more, the raid form (single raid, raids created from the calendar, *Edit the raid*) shows a
  **Discord channel for the announcement** list. The default channel is selected first, and used when nothing is
  chosen.
- The announcement, the reminder, the lock, the finalized roster and the summary of a raid all go to its channel.
  A duplicated raid keeps the channel of the original.
- Changing the channel of a raid moves everything the bot posted about it: the announcement, the reminder, the
  lock, the roster and the summary are removed from the old channel and posted again in the new one, in the same
  order and without pinging anyone a second time. Deleting a raid removes all its messages too.
- **Admin** → *Send a test message on Discord* posts in every ticked channel and names the ones the bot cannot
  write in.

`DISCORD_CHANNEL_ID` (one ID, or several separated by commas) still works: it is used as long as no channel is
ticked on the website, and it is what the list offers when the bot cannot read the server's channels.

Once the bot can post in a channel, it sends every message itself and `DISCORD_WEBHOOK_URL` is no longer used.

The day after a raid (`ANNOUNCEMENT_KEEP_HOURS`), the bot removes its announcement, reminders, lock and roster
messages from the channel. Only the loot summary stays. Messages posted by a webhook, without the bot, are never
removed.

Private replies are removed after 10 minutes without a click; an officer can turn this off in **Admin → Discord**.

**Automatic cleanup** (**Admin → Discord**, off by default, channel by channel) goes further: in the ticked channels,
every message older than that delay is permanently deleted, players' messages and loot summaries included. Only the
messages of active raids and pinned messages stay. The bot needs *Manage Messages* and *Read Message History* there.

### What players see

The announcement lists the roster like Raid-Helper does: a summary line, tanks first, then one column per
class; in front of each name, the specialization icon and the sign-up order. `👍` means picked by an
officer. The summary also says how many players have placed their reserves; each player checks their own with
**My reserves**.

Buttons: **Sign up**, **Absent**, **Reserve**, **My reserves**, **Open on the website**. Replies are private
(only the player sees them). Discord shows the same buttons to everyone under an announcement, so they carry the number
of answers; in the private reply, the player's own answer is highlighted (**✅ You're signed up**) and the others change it. A player who has never opened the website clicks **Sign up**: the bot asks for the
character's name (and class if the armory does not know it), creates it, signs them up, and offers a
specialization menu.

### Slash commands

Names follow the installation language (`LANGUAGE`).

| English | French | What it does |
|---|---|---|
| `/raids` | `/raids` | upcoming raids, where you stand, and a button for your next step |
| `/signup` | `/inscription` | sign up (character and role of your choice) |
| `/absent` | `/absent` | declare yourself absent from a raid |
| `/reserve item:` | `/reserve objet:` | place a token: type a few letters, Discord suggests items with boss and bonus |
| `/my-reserves` | `/mes-reserves` | see and remove your tokens |
| `/bonus` | `/bonus` | your current luck bonuses |
| `/character name:` | `/personnage nom:` | add a character (looked up in the armory) |
| `/manage` | `/gestion` | officers: raid status, players without a reserve, lock/reopen, send the reminder |
| `/help` | `/aide` | how it works, in five lines |

Rules are the same as on the website — it is the same code: a reserve placed in Discord shows up on the site
at once, and the other way round. The reminder before reserves close is sent as a direct message with links
back to the site and to the announcement (commands and buttons only work on the guild's server, not in DMs).

### Troubleshooting

| Symptom | Cause |
|---|---|
| *Discord refuses* when registering commands | the bot is not on the server, or was invited without `applications.commands` |
| Discord rejects the Interactions Endpoint URL | wrong `DISCORD_PUBLIC_KEY`, or the app was not restarted |
| Commands show but never answer | the Interactions Endpoint URL is not set |
| No announcement when a raid is created | no channel is ticked in *Rules* (and `DISCORD_CHANNEL_ID` is empty), or the bot cannot see or write in the raid's channel (*Missing Access*) |
| Commands still in the old language | click *Register the bot commands* again after changing `LANGUAGE` |
