"""Show the pending tasks the engine sees in the knowledge graph, and any urgency boost.

Usage:  python -m app.graph_check
"""
from datetime import datetime

from app.config import DONE_IN_GRAPH_FILE, NEO4J_PASSWORD, NEO4J_URI, NEO4J_USER
from app.graph import GraphTaskRepository, connect
from app.urgency import graph_boost


repo = GraphTaskRepository(
    connect(NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD),
    DONE_IN_GRAPH_FILE
)
repo.check_connection()

now = datetime.now().astimezone()
tasks = sorted(repo.get_pending_tasks(), key=lambda t: t.deadline)

print(f"{len(tasks)} pending tasks in the graph\n")

for task in tasks:
    boosted, note = graph_boost(task, now)
    print(f"{task.id}  {task.deadline:%a %H:%M}  {boosted.priority:<8} {task.title}")

    if note:
        print(f"      {note}")