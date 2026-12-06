# Loot systems and rules

Lootwarden supports two loot systems. The guild picks one in **Admin → Rules**, and any single raid can use the
other through its own *Raid rules*.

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
- The “+1” is shown next to each name in the roster, resets at every raid, and appears in the raid summary.
- Tracking continues: awards, attendance, profiles, dashboard, summaries.
- **SR+ bonuses are frozen** during these raids: they neither grow nor reset, so you can alternate both systems
  without losing what players have earned.

## Tunable rules

Rules are set for the guild and can be changed for a single raid. A locked raid keeps the rules it had at that
moment.

| Setting | What it decides |
|---|---|
| How loot is awarded | SR+, or MS > OS +1 |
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
