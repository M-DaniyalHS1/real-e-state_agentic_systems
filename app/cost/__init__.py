"""The cost ledger (week 10): what every AI model call costs, and who made it.

    prices.py  turns a model name and a token count into dollars (and rupees)
    ledger.py  writes one row per model call and adds the rows up later

The model client (app/llm/client.py) records every call here, tagged with
its task and agent. The KPI and Cost Report agent (app/agents/kpi_report.py)
and the cost comparison (app/eval/costs.py) read it back.
"""
# Bring the main pieces up to this folder's level, so other files can write
# "from app.cost import X" instead of naming the exact file.
from app.cost.ledger import CostLedger, config_name
from app.cost.prices import Price, price_call, price_for

# __all__ = the names this folder offers to the rest of the project.
# If you add a new piece above, add its name here too.
__all__ = ["CostLedger", "Price", "config_name", "price_call", "price_for"]
