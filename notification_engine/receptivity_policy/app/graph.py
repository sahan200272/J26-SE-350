"""
Read tasks from the team's knowledge graph (Neo4j).

Component 3 owns the graph and writes to it. Component 4 only reads it.
"""

import json
from datetime import datetime
from pathlib import Path

from neo4j import GraphDatabase

from app.tasks import Task


PENDING_TASKS = """
MATCH (t:Task)
WHERE t.status = 'pending' AND t.deadline IS NOT NULL
OPTIONAL MATCH (t)-[:BLOCKS]->(waiting:Task {status: 'pending'})
WITH t, count(DISTINCT waiting) AS blocks
OPTIONAL MATCH (t)-[:INVOLVES]->(person:Person {important: true})
WITH t, blocks, count(DISTINCT person) AS important_people
OPTIONAL MATCH (t)-[:RELATED_TO]->(meeting:Meeting)
RETURN t.id AS id, t.title AS title, t.deadline AS deadline,
       coalesce(t.priority, 'normal') AS priority,
       t.source_sentence AS source_sentence,
       blocks, important_people, collect(meeting.start) AS meeting_starts
"""


def connect(uri, user, password):
    """Prepare a connection to Neo4j. Nothing is sent until the first query (or
    check_connection)."""
    return GraphDatabase.driver(uri, auth=(user, password))


def to_datetime(value):
    """Neo4j gives back its own DateTime type; dates saved as text work too."""
    if value is None:
        return None

    result = (
        value.to_native()
        if hasattr(value, "to_native")
        else datetime.fromisoformat(str(value))
    )

    return result if result.tzinfo else result.astimezone()  # no time zone given: assume this computer's


class GraphTaskRepository:
    """Same two methods as FakeTaskRepository, so the engine doesn't notice the switch."""

    def __init__(self, driver, done_file):
        self.driver = driver
        self.done_file = Path(done_file)

    def check_connection(self):
        """Fail early, with a clear message, if Neo4j isn't running or the password is wrong."""
        self.driver.verify_connectivity()

    def get_pending_tasks(self):
        records = self.driver.execute_query(PENDING_TASKS).records
        finished = self._finished_here()

        return [
            Task(
                id=r["id"],
                title=r["title"],
                deadline=to_datetime(r["deadline"]),
                priority=r["priority"],
                source_sentence=r["source_sentence"],
                blocks=r["blocks"],
                important_people=r["important_people"],
                meeting_starts=[
                    to_datetime(s) for s in r["meeting_starts"] or []
                ],
            )
            for r in records
            if r["id"] not in finished
        ]

    def mark_done(self, task_id):
        """Remember locally that the user finished this task.
        Only Component 3 writes to the graph (team agreement), so we don't
        change it here. When Component 3 offers a 'mark done' address,
        this method will call it instead.
        """
        finished = self._finished_here() | {task_id}

        self.done_file.write_text(
            json.dumps(sorted(finished), indent=2),
            encoding="utf-8",
        )

    def _finished_here(self):
        if not self.done_file.exists():
            return set()

        return set(
            json.loads(self.done_file.read_text(encoding="utf-8"))
        )