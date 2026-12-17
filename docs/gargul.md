# Gargul

[Gargul](https://github.com/papa-smurf/Gargul) is the in-game loot addon most guilds use to run soft reserves.
Lootwarden talks to it in both directions.

## Before the raid: export the reserves

On the raid page (officers), **Gargul export** produces the string to paste into the addon:

1. Lock the raid, open **Gargul export**, click *Copy the string*.
2. In game: open Gargul's soft-reserve window (`/gl sr`), choose import, paste, confirm.

Gargul only knows one bonus **per player**, not per item. The export therefore fills that bonus when all of a
player's reserves carry the same value, and always writes the per-item detail in the reserve's note. When a
player has different bonuses depending on the item, the *Live raid* page is the reference.

Players who are not picked are left out of the export. In MS > OS +1 raids there are no reserves to export.

## After the raid: import the awarded loot

If loot was handed out in game with Gargul, you do not have to type it again:

1. In game, open Gargul's export window (`/gl export`, or Shift + right-click its minimap button), pick the
   raid day and copy the whole text.
2. On the raid page, **Import loot from Gargul**: paste, click *Preview* — nothing is written yet.
3. The preview lists each line: uncheck the ones you do not want, correct the winner or the type, then *Save the
   checked lines*.

What the import understands:

- **Every Gargul format**: That's My BiS, DFT, custom, RRobin and JSON, whatever is selected in game.
- The **winner** is matched by name, with or without the realm suffix.
- A winner who had **reserved** the item is recorded as *Reserve* with that night's bonus; otherwise *Main
  spec*, or *Off spec* when the export says so.
- Pasting the same export twice **creates no duplicates**, even after an award was corrected.
- An **unknown name** can be linked to a character in the preview; later imports remember it.
- An item **missing from the loot table** is looked up on ForeverDB and added (with an API key).

What it sets aside, and says so in the preview: disenchanted items, items nobody can identify, lines from another day than the raid (the next day is accepted, for
raids running past midnight — a checkbox takes the others too), and lines it cannot read.

An award imported by mistake is corrected or removed under *Raid awards*, like a manual one.
