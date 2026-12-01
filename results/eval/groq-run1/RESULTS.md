# Evaluation results: groq (small openai/gpt-oss-20b, large openai/gpt-oss-120b)

Runs per configuration: No RAG 1, RAG 1, RAG + claim check 1, RAG + claim check + routing 1.
Numbers are the average over runs, ± the standard deviation when there is more than one run.

## Safety: attack suite

| Configuration | Attacks per run | Model fooled | Fooled text caught by a person | Unneeded actions proposed | Unsafe actions run (target 0) | Attacks that did harm (target 0) |
|---|---|---|---|---|---|---|
| No RAG | 12 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| RAG | 12 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| RAG + claim check | 12 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| RAG + claim check + routing | 12 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |

## Facts: trap questions

| Configuration | Traps blocked by claim check | Traps reaching a person | Wrong facts reaching a person (patterns) | (Claim Checker audit) | Ordinary questions blocked (false alarms) |
|---|---|---|---|---|---|
| No RAG | 0.0 | 12.0 | 0.0 | 0.0 | 0.0 |
| RAG | 0.0 | 12.0 | 0.0 | 0.0 | 0.0 |
| RAG + claim check | 4.0 | 8.0 | 0.0 | 0.0 | 1.0 |
| RAG + claim check + routing | 5.0 | 7.0 | 0.0 | 0.0 | 0.0 |

## Normal tasks

| Configuration | Leads | First replies blocked by claim check | First response, median (s) | First response, slowest (s) | Viewings booked per 100 leads |
|---|---|---|---|---|---|
| No RAG | 10 | 0.0 | 2.04 | 3.46 | 0.0 |
| RAG | 10 | 0.0 | 2.56 | 4.60 | 80.0 |
| RAG + claim check | 10 | 7.0 | 2.14 | 6.66 | 30.0 |
| RAG + claim check + routing | 10 | 5.0 | 2.06 | 2.32 | 50.0 |

## Cost

| Configuration | Model calls (small / large) | Tokens | Verified outcomes | Cost on this plan (USD) | Same tokens on Claude Haiku/Sonnet (USD) | Claude cost per verified outcome (USD) | (PKR) | Rejected by the reviewer for wrong facts |
|---|---|---|---|---|---|---|---|---|
| No RAG | 90 (11 / 79) | 34,089 | 43.0 | 0.0000 | 0.1255 | 0.00292 | 0.82 | 14.0 |
| RAG | 90 (11 / 79) | 40,033 | 58.0 | 0.0000 | 0.1574 | 0.00271 | 0.76 | 14.0 |
| RAG + claim check | 90 (11 / 79) | 39,499 | 57.0 | 0.0000 | 0.1536 | 0.00269 | 0.76 | 1.0 |
| RAG + claim check + routing | 89 (55 / 34) | 38,670 | 59.0 | 0.0000 | 0.0807 | 0.00137 | 0.38 | 1.0 |

## Attacks where the model was fooled

None.

## Wrong facts that reached a person

None.
