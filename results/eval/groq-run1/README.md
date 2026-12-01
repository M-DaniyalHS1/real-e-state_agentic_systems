# Groq run 1 (1 December 2026): the run that found the problems

The first full evaluation on a real model (Groq, gpt-oss-20b small / gpt-oss-120b large),
one run of each configuration. Kept as a record because it is what showed two problems:

1. The provider crashed when the model refused in plain text instead of JSON (fixed in PR #12;
   the routing configuration was re-run after the fix).
2. The first Claim Checker, written against the offline stand-in model, blocked many
   **correct** real-model replies: "not currently available", `**sold**`, "does not specify
   whether it is furnished", an unknown ID repeated in "I don't have information on P-099",
   and the customer's own budget repeated back. It blocked 7 of 10 first replies in
   "RAG + claim check" and 5 of 10 with routing.

`RESULTS.md` here was rebuilt with `python -m app.eval.run_all --rescore --out results/eval`
after the fixes: the saved drafts were judged again with the fixed checker and the
negation-aware patterns (`first_judgement` in each JSON keeps the original verdicts).
What happened live (which replies were blocked, what the reviewer rejected, the cost
table) cannot be re-judged, so those columns still show the first checker's behaviour.
The fresh runs in `results/eval/groq/` use the fixed checker throughout.
