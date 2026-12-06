# Translating

The interface ships in **French** (the language it is written in) and **English**. `LANGUAGE` in `.env` picks
the language of the whole installation: pages, messages, Discord announcements, the bot and its slash
commands.

## How it works

French text is written directly in the code, wrapped in a translation call; other languages replace it with
their equivalent from a catalog:

- in a template: `{{ _("Créer un raid") }}`, with variables as `{placeholders}`:
  `{{ _("{n} inscrit(s)", n=count) }}`;
- in Python: `t("Raid créé.")`;
- in `app.js`: `T("Annuler")` — the strings the script needs are listed in `JS_STRINGS` (`app/i18n.py`) and
  handed to the page.

Catalogs are plain JSON files, `{"French source": "translation"}`, in `app/locales/<language>/`. All files of
a language directory are merged. A text without a translation is shown in French: nothing breaks.

Labels such as classes, roles and statuses are dictionaries that translate themselves when read
(`app/models.py`), and the bot's command names per language are in `COMMAND_NAMES` (`app/discord_bot.py`).

## Adding a language

1. Copy `app/locales/en/` to `app/locales/<code>/` (for example `de`) and translate the **values** of each
   file. Keep every `{placeholder}`, HTML tag, emoji and line break exactly as in the key.
2. Declare the language in `LANGS` (`app/i18n.py`).
3. Optional: add the slash-command names for your language to `COMMAND_NAMES` (lower case, no spaces, 32
   characters at most — Discord's rules), and a `app/charter_default.<code>.md` starter charter.
4. Set `LANGUAGE=<code>`, restart, and click *Register the bot commands* in Admin.

Pull requests with new languages are welcome.

## Checking a translation

```sh
python tools/i18n_check.py        # templates: untranslated or unwrapped text
pytest tests/test_i18n.py         # catalog completeness, placeholders, an English crawl of the site
```

`tests/test_i18n.py` fails when a text of the code or of a template has no English translation, when a
translation loses a placeholder, or when French words show up on an English page.

## What is not translated

- Data: item names come from ForeverDB in `FOREVERDB_LANG`; raid titles, notes and the charter are whatever
  officers typed.
- Page addresses stay in French (`/butin`, `/calendrier`, `/reglages`…): they are identifiers, not text.
- Lines written before a language change (officers' log, loot sync status, the instances seeded at first
  start) keep their original language.
