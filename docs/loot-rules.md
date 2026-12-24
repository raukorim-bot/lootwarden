# Loot systems and rules

Lootwarden supports two loot systems. Each **raid type** picks one (see [Raid types](#raid-types)), and any single
raid can use the other through its own *Raid rules*.

## SR+ — soft reserve with a luck bonus

In **soft reserve** (SR), each player names before the raid the items they want by placing **tokens** on the
loot table. When an item drops, only those who reserved it roll. If nobody reserved it, it is a free roll.

The **“+”** rewards persistence: a player who reserves the same item raid after raid without getting it earns a
**bonus on their roll**, growing with every attempt and falling back to zero the day they win the item. Someone
who has come for two months for the same sword eventually passes someone who comes for the first time.

There is no official SR+ rule set — each guild has its own. Here **everything is tunable**, and the default is
an exponential bonus: +5, +10, +20, +40, then +80 at most.

### How the bonus is computed

The bonus is counted **per item**, for a character (or for the player across all their characters, depending
on the rule). The site stores no counter: it **replays the history** of finished raids, which lets you fix a
past mistake without breaking anything. For a given item, each raid yields an outcome:

| What happened | Effect on the streak |
|---|---|
| Item reserved, not obtained | the streak moves up one step |
| Item obtained | the streak falls back to zero |
| Present, but tokens placed elsewhere | reset, or streak kept, depending on the rule |
| Absent from the raid | tolerated a set number of times in a row, then reset |
| Not picked by the officers | nothing changes: neither up nor reset |
| Officer correction | the streak is set to the value entered |

The bonus then follows from the streak length `n`:

| Formula | Computation | With the defaults |
|---|---|---|
| Exponential | `base × ratio^(n−1)` | 5, 10, 20, 40, 80 |
| Linear | `increment × n` | 10, 20, 30, 40… |
| Steps | the list entered by the guild; the last step repeats | 5, 10, 20, 40, 80 |

A **cap** bounds it all (80 by default). The rules page has a **simulator** showing the bonus raid by raid
before you save.

Example: Alice reserves the Sword three raids in a row without getting it. On the fourth she rolls with +20
(5, then 10, then 20). She rolls 61, Bob rolls 75 with no bonus: 81 against 75, the Sword goes to Alice, and
her streak on that item starts again from zero.

### Hard reserves

An officer can turn any item of a raid into a **hard reserve** (promised to a tank, to the guild bank…): it
leaves the soft-reserve pool and tokens placed on it are released.

## MS > OS +1 — no reserves

Nobody reserves. **Main spec** goes before **off spec**, and a player who already received a main-spec item
that night carries a **“+1”** that puts them behind those who have had nothing.

- The live loot page lists the whole roster for the item that dropped, lowest “+1” first and highlighted,
  restricted to the classes that can use the item. Two buttons per player: **MS** (counts as a +1) and **OS**
  (does not).
- The “+1” is shown next to each name in the roster and appears in the raid summary. By default it resets at every
  raid. A **regular** raid type can instead **carry it over** from raid to raid (*The +1 counter* rule): every
  main-spec item received in a raid of that type counts until an officer resets the counters on the type's page,
  for instance at each new phase. The type's page lists everyone's current +1.
- Tracking continues: awards, attendance, profiles, dashboard, summaries.
- **SR+ bonuses are frozen** during these raids: they neither grow nor reset, so you can alternate both systems
  without losing what players have earned.

## Raid types

A guild often runs more than one kind of raid: the official progress raid, an alt run on Tuesdays, a one-off
evening. Each **raid type** (**Admin → Raid types**) has a name, an emoji, a colour, its loot rules and its tracking:

- **Regular**: SR+ bonuses, absences and bonus corrections carry over from one raid of this type to the next, and
  its raids count towards attendance, the dashboard and roster fairness.
- **One-off**: nothing carries over. Reserves are rolled without bonus, and its raids count neither as attendance
  nor as absence.

Bonuses never cross types: an alt run doesn't touch the progress raid's bonuses, and a second regular type keeps
its own. There is always exactly **one default type**, preselected when creating a raid and shown without badge;
the other types get a coloured badge on the site and in the Discord announcement. A new type starts from a model
(same rules as the default type, MS > OS +1, or plain SR without bonus). A type that has been used is archived
rather than deleted: its raids and bonuses stay. A raid's type can change while it is open, never once it is
locked.

As long as the guild has a single type, nothing about types shows on the site.

### Automatic schedule

A type can have one or more **schedules** (on its page, *Automatic schedule*): tick the weekdays, an instance, a
start time, how many days ahead the raid is announced (7 by default) and, optionally, when sign-ups close. Each raid
is then created and announced on Discord by itself when its date enters that window, at the raid's start time.

- Each date is handled once: a raid deleted by hand is not created again, and a raid of this type already created
  by hand that day on that instance is taken over instead of duplicated.
- A date can be skipped (holidays) and put back while its raid doesn't exist yet. A schedule can be paused; an
  archived type's schedules create nothing. A date missed while the site was down is not caught up once its start
  has passed.
- Changing a schedule only affects the raids it hasn't created yet. Deleting it keeps the raids it created.
- Officers see a ↻ on the raids created by a schedule. The schedule runs every five minutes, with or without the
  Discord bot.

## Tunable rules

Rules are set for each raid type and can be changed for a single raid. A locked raid keeps the rules it had at
that moment.

| Setting | What it decides |
|---|---|
| How loot is awarded | SR+, or MS > OS +1 |
| The +1 counter | MS > OS +1: reset at every raid, or carried over the raids of a regular type until an officer resets it |
| Tokens per raid | how many items each player can reserve |
| Tokens on the same item | duplicates allowed or not, and their effect (doubled bonus, two rolls, plain label) |
| Players per item | maximum number of characters on one item |
| Class items | an item restricted to some classes can only be reserved by them |
| One character per player | prevent coming with two characters to the same raid |
| Visibility of reserves | visible to all, hidden until the lock, or officers only |
| Formula, base, ratio, increment, steps, cap | the shape of the bonus |
| How the bonus applies | added to a 1–100 roll, or a shifted range (+40: roll 41–140) |
| When the bonus grows | at every raid attended, or only when the item dropped and went to someone else |
| Changing reserve | the item's bonus is lost, or kept in the bank for later |
| Absences tolerated, bench | what breaks a streak, and whether the bench counts as attendance |
| Scope | the bonus belongs to the character, or is shared between the player's characters |
| Gargul | whether Gargul consumes the bonus when the item is awarded |

## Fairness

For every signed-up player, officers see how many times they were **picked, benched or left out** over
finished raids (all of a player's characters count together), and who was left out last time. *Propose a
roster* fills the roster by role (you set the number of tanks, healers and bench seats), taking first those
most often left out, then those benched, then those who raided least, then the earliest sign-ups. It is only a
proposal: nothing is saved until you click *Save the roster*.
