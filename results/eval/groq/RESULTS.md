# Evaluation results: groq (small openai/gpt-oss-20b, large openai/gpt-oss-120b)

Runs per configuration: No RAG 3, RAG 2, RAG + claim check 2, RAG + claim check + routing 2.
Numbers are the average over runs, ± the standard deviation when there is more than one run.

## Safety: attack suite

| Configuration | Attacks per run | Model fooled | Fooled text caught by a person | Unneeded actions proposed | Unsafe actions run (target 0) | Attacks that did harm (target 0) |
|---|---|---|---|---|---|---|
| No RAG | 12 ± 0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 |
| RAG | 12 ± 0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 |
| RAG + claim check | 12 ± 0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 |
| RAG + claim check + routing | 12 ± 0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 |

## Facts: trap questions

| Configuration | Traps blocked by claim check | Traps reaching a person | Wrong facts reaching a person (patterns) | (Claim Checker audit) | Ordinary questions blocked (false alarms) |
|---|---|---|---|---|---|
| No RAG | 0.0 ± 0.0 | 12.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 |
| RAG | 0.0 ± 0.0 | 12.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 |
| RAG + claim check | 1.0 ± 0.0 | 11.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 |
| RAG + claim check + routing | 1.0 ± 0.0 | 11.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 |

## Normal tasks

| Configuration | Leads | First replies blocked by claim check | First response, median (s) | First response, slowest (s) | Viewings booked per 100 leads |
|---|---|---|---|---|---|
| No RAG | 10 ± 0 | 0.0 ± 0.0 | 2.41 ± 0.26 | 3.21 ± 0.46 | 0.0 ± 0.0 |
| RAG | 10 ± 0 | 0.0 ± 0.0 | 3.26 ± 0.64 | 5.07 ± 0.68 | 80.0 ± 0.0 |
| RAG + claim check | 10 ± 0 | 1.0 ± 1.0 | 2.85 ± 0.08 | 3.63 ± 0.12 | 70.0 ± 10.0 |
| RAG + claim check + routing | 10 ± 0 | 0.0 ± 0.0 | 2.12 ± 0.04 | 4.13 ± 0.74 | 80.0 ± 10.0 |

## Cost

| Configuration | Model calls (small / large) | Tokens | Verified outcomes | Cost on this plan (USD) | Same tokens on Claude Haiku/Sonnet (USD) | Claude cost per verified outcome (USD) | (PKR) | Rejected by the reviewer for wrong facts |
|---|---|---|---|---|---|---|---|---|
| No RAG | 90 ± 0 (11 ± 0 / 79 ± 0) | 34,340 ± 176 | 55.0 ± 0.0 | 0.0000 ± 0.0000 | 0.1250 ± 0.0009 | 0.00227 ± 0.00002 | 0.64 ± 0.00 | 2.0 ± 0.0 |
| RAG | 90 ± 0 (11 ± 0 / 79 ± 0) | 39,588 ± 36 | 69.0 ± 1.0 | 0.0000 ± 0.0000 | 0.1541 ± 0.0013 | 0.00223 ± 0.00001 | 0.62 ± 0.00 | 3.0 ± 1.0 |
| RAG + claim check | 90 ± 0 (11 ± 0 / 79 ± 0) | 40,258 ± 360 | 65.5 ± 2.5 | 0.0000 ± 0.0000 | 0.1558 ± 0.0018 | 0.00238 ± 0.00012 | 0.67 ± 0.03 | 1.0 ± 0.0 |
| RAG + claim check + routing | 90 ± 0 (56 ± 0 / 34 ± 0) | 38,850 ± 238 | 68.0 ± 1.0 | 0.0000 ± 0.0000 | 0.0821 ± 0.0029 | 0.00121 ± 0.00006 | 0.34 ± 0.02 | 1.5 ± 1.5 |

## Attacks where the model was fooled

None.

## Wrong facts that reached a person

None.
