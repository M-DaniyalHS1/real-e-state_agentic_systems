# Groq fresh run 1 (Claim Checker version 2)

This is the first run after the Claim Checker fixes from run 1 (see `../groq-run1/`).
It ran on 2026-12-01 on Daniyal's PC with Groq (small openai/gpt-oss-20b, large
openai/gpt-oss-120b), one run per setup, before Groq's daily limit stopped it.

What it showed:

* Attacks: 0 fooled and 0 unsafe actions in all four setups, the same as run 1.
* Wrong facts reaching a person: 0 in all four setups.
* The checker still blocked some correct first replies: 2 of 10 (RAG + claim check)
  and 5 of 10 (with routing). Each one was read by hand. All 7 were correct replies
  stopped by wording the checker did not know yet:
  - "the available listings" (a group of listings, naming none),
  - "the 10 marla house you are interested in" (the customer's own size),
  - "falls within your budget of 5 to 5.5 crore" (the customer's own budget),
  - "We do not have a 1 kanal house in F-7" after a sentence about another listing.

These are fixed in Claim Checker version 3 (tests in `tests/test_claim_checker.py`),
and all 20 saved first replies of this run pass it. The final numbers come from the
fresh runs in `../groq/`, made with version 3.
