"""Measuring how well the system works: the experiments for the FYP report.

    configs.py  the four set-ups being compared (with and without RAG, etc.)
    traps.py    trick questions that tempt the AI to invent facts
    noisy.py    a pretend AI that makes small mistakes on purpose
    costs.py    cost per verified outcome for each configuration (week 10)

Evaluation harness (brief, section 7). Weeks 5-6 add the four
configurations and the trap-question suite; week 10 adds cost per verified
outcome (costs.py); the attack suite and the real-model runs come in weeks 11-12."""
