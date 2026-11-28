"""Read-only data tools. Agents get facts (areas, prices, availability) from
here, never from the model. Later these become MCP servers with sandbox
adapters.

In plain words: when a customer asks "what is the price of P-003?", the
answer comes from the database through these tools, not from the AI's
imagination. AI models can make up numbers; the database cannot.

    listings.py  look up properties: price, size, status, amenities
    staff.py     find which staff member covers an area
    actions.py   carry out actions that were allowed or approved
"""
