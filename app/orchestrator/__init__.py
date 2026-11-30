"""The orchestrator: receives every task and coordinates the agents. See orchestrator.py."""
# Bring the main pieces up to this folder's level, so other files can write
# "from app.orchestrator import X" instead of naming the exact file.
from app.orchestrator.orchestrator import Orchestrator, TaskResult

# __all__ = the names this folder offers to the rest of the project.
# If you add a new piece above, add its name here too.
__all__ = ["Orchestrator", "TaskResult"]
