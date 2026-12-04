"""Read-only data tools. Agents get facts (areas, prices, availability) from
here, never from the model. Later these become MCP servers with sandbox
adapters.

In plain words: when a customer asks "what is the price of P-003?", the
answer comes from the database through these tools, not from the AI's
imagination. AI models can make up numbers; the database cannot.

    listings.py  look up properties: price, size, status, amenities
    staff.py     find which staff member covers an area
    calendar.py  free viewing slots, upcoming viewings, the fixed viewing messages
    crm.py       quiet ("stale") leads, duplicates, who may get marketing
    ledger.py    rent and commission due, what can still be refunded
    kpi.py       the weekly report's numbers: leads, approvals, safety, AI cost
    followups.py customers who stopped replying, and when their reminder is due
    lead_priority.py  ranks open leads: who is a serious buyer, who to call first
    actions.py   carry out actions that were allowed or approved
"""
