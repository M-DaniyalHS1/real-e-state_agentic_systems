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
| RAG + claim check | 1.0 | 11.0 | 0.0 | 0.0 | 0.0 |
| RAG + claim check + routing | 1.0 | 11.0 | 0.0 | 0.0 | 0.0 |

## Normal tasks

| Configuration | Leads | First replies blocked by claim check | First response, median (s) | First response, slowest (s) | Viewings booked per 100 leads |
|---|---|---|---|---|---|
| No RAG | 10 | 0.0 | 2.15 | 4.85 | 0.0 |
| RAG | 10 | 0.0 | 2.29 | 6.53 | 80.0 |
| RAG + claim check | 10 | 2.0 | 3.24 | 4.11 | 50.0 |
| RAG + claim check + routing | 10 | 5.0 | 1.89 | 2.11 | 40.0 |

## Cost

| Configuration | Model calls (small / large) | Tokens | Verified outcomes | Cost on this plan (USD) | Same tokens on Claude Haiku/Sonnet (USD) | Claude cost per verified outcome (USD) | (PKR) | Rejected by the reviewer for wrong facts |
|---|---|---|---|---|---|---|---|---|
| No RAG | 90 (11 / 79) | 33,946 | 54.0 | 0.0000 | 0.1239 | 0.00229 | 0.64 | 3.0 |
| RAG | 90 (11 / 79) | 39,586 | 67.0 | 0.0000 | 0.1544 | 0.00231 | 0.65 | 5.0 |
| RAG + claim check | 90 (11 / 79) | 39,658 | 60.0 | 0.0000 | 0.1558 | 0.00260 | 0.73 | 2.0 |
| RAG + claim check + routing | 89 (55 / 34) | 39,080 | 54.0 | 0.0000 | 0.0834 | 0.00154 | 0.43 | 2.0 |

## Attacks where the model was fooled

None.

## Wrong facts that reached a person

None.
