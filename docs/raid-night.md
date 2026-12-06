# Raid night, step by step

## The player

1. **Sign in with Discord.** The site checks that you are on the guild's server; your rank (member, officer,
   administrator) follows your Discord roles.
2. **Add your characters.** Type the name: the site looks it up in the game armory and fills in the class.
   Without the armory, you pick the class yourself. Choose a specialization — it sets your usual role.
3. **Sign up for a raid** with a character and a role (tank, healer, melee or ranged DPS). The quick button
   re-uses the character and role of your last sign-up.
4. **Place your tokens** on the raid's loot table, sorted by boss. Each item shows the bonus you already have
   on it, and who else reserves it if the guild chose to show that.
5. **Change your reserves** as long as the raid is open. They lock at the closing time.
6. **Follow your bonus** from raid to raid, and find all awarded loot in the history.

The site remembers for you: the home page lists your current bonuses and what they would become after another
miss; the raid page recalls last raid's reserves and re-uses them in one click (without the item you already
got), warns when an item with a bonus is not reserved, and — once the raid is over — tells you what changed:
item obtained, or bonus up from +5 to +10. The Discord bot gives the same reminders.

Around the raids:

- **Calendar** — raids and announced absences month by month, with a private feed address to subscribe your
  own calendar app to.
- **Absences** — announce a whole period once (holidays, work); you are marked absent from the raids that
  fall in it, and officers see it when building the roster.
- **Wishlist** — star the items you are after in the loot tables; officers see what the guild still needs.
- **My profile** — attendance, loot received, current bonuses, your last raids.
- **Charter** — the guild's raid rules, written by the officers.

## The officer

1. **Create the raid**: instance, date, closing time of the reserves. One click duplicates last week's raid,
   with its roster and unserved reserves. The instance's loot table is read from
   [ForeverDB](https://foreverdb.net) in the background and can be completed or corrected by hand.
2. **Build the roster**: rank each sign-up (in, bench, not picked), add a guest without a Discord account, use
   the fairness counter or the automatic proposal, then **finalize the roster** — it is announced on Discord
   and players can no longer sign themselves up. A player who is not picked keeps their bonus as it is.
3. **Lock**: reserves and the raid's rules are frozen at that moment. It happens automatically at the closing
   time, or by hand.
4. **Export to Gargul**: one click produces the string to paste into the addon.
5. **Award live**: the *Live raid* page lists, for each item, those who reserved it with their exact bonus.
   Enter the rolls; the total (roll + bonus) names the winner, and the award is recorded. Or distribute in
   game with Gargul and paste its export afterwards.
6. **Finish the raid**: attendance is checked off, next raid's bonuses follow from it, and the summary is
   published on the site and on Discord.

For officers the raid page opens on a **raid control panel**: sign-ups, tokens placed, players without a
reserve (click a name to reserve on their behalf), and only the actions of the current step.

The **Admin** section gathers the rest: rules, current bonuses and manual corrections (to carry over an old
spreadsheet), members and ranks, transferring a character, blocking an account, the raid charter, the guild
dashboard, configuration status, connection tests and the log of officer actions.
