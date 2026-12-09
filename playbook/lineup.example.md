# Lineup playbook

How I set a lineup beyond the projections. The optimizer makes the clear corrections (injuries, byes,
gains above the close-call margin) and forces my locks in; the advise node reads this file to decide
the close calls that are left, picks one of the two players at each spot, and names the principle.

The numbers behind the words live in `ffagent.yaml` under `lineup:` — close-call margin (ppg), lock
ranks per position, how far a lock may override a projection, the underdog margin that flips floor to
ceiling, and the TE rank that keeps a flex spot. Write the rule here; set the number there.

## Principles

<!-- e.g. when I'm the underdog I chase ceiling; favored, I protect the floor. How much a bad matchup
     moves me off a projection. How I treat Questionable in the early slate vs late. Hot hands.
     Positional value: when a lower-projected RB beats a higher-projected WR for me, and why.
     Locks: who starts every week he is active, whatever the projection says. -->

-

## Format-conditional rules

<!-- Same vocabulary as waivers.md: format, superflex, flex count, scoring. Never name a league. -->

-

## Matchup rules

-

## Injury / practice-report rules

-

## Floor vs ceiling rules

<!-- The agent tells the node whether I'm in floor mode (favoured, or behind by less than the underdog
     margin) or ceiling mode, with both projected totals. Say what each mode means for a close call. -->

-

## Cases

### Case: <short title>
- Format / week:
- Situation (my lineup, the alternative, opponent context):
- Agent / projections said:
- I did:
- Why:
