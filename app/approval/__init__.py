"""Approval Agent (weeks 3-4).

Rule-based, no language model. Rules run in order and default to deny; each
approval is bound to the exact action, single-use and expiring. Not built in
week 1: the orchestrator refuses any agent with needs_approval=True until
this exists.
"""
