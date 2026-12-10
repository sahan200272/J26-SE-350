"""Tests for the graph repository, using a pretend Neo4j so they run without a 
database.""" 
from datetime import datetime, timedelta, timezone 
from types import SimpleNamespace 
 
from neo4j.time import DateTime 
 
from app.graph import GraphTaskRepository, to_datetime 
 
DEADLINE = datetime(2026, 10, 15, 17, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))) 
 
 
class PretendDriver: 
    """Answers every query with the rows we give it, like Neo4j would.""" 
 
    def __init__(self, rows): 
        self.rows = rows 
 
    def execute_query(self, query, **parameters): 
        return SimpleNamespace(records=self.rows) 
 
 
def row(task_id="G01", deadline=DateTime.from_native(DEADLINE), meetings=()): 
    return {"id": task_id, "title": "Send progress report", "deadline": deadline, 
            "priority": "normal", 
            "source_sentence": "I'll send it by Thursday.", "blocks": 1, 
            "important_people": 0, 
            "meeting_starts": list(meetings)} 
 
 
def test_rows_become_tasks(tmp_path): 
    repo = GraphTaskRepository(PretendDriver([row()]), tmp_path / "done.json") 
    [task] = repo.get_pending_tasks() 
    assert task.id == "G01" and task.blocks == 1 
    assert task.deadline == DEADLINE                       # Neo4j's DateTime turned into Python's 
    assert task.source_sentence == "I'll send it by Thursday." 
 
 
def test_text_dates_and_missing_time_zones_are_accepted(): 
    assert to_datetime("2026-10-15T17:00:00+05:30") == DEADLINE 
    assert to_datetime("2026-10-15T17:00:00").tzinfo is not None 
 
 
def test_meeting_times_are_converted(tmp_path): 
    meeting = DateTime.from_native(DEADLINE - timedelta(hours=3)) 
    repo = GraphTaskRepository(PretendDriver([row(meetings=[meeting])]), tmp_path / 
"done.json") 
    assert repo.get_pending_tasks()[0].meeting_starts == [DEADLINE - timedelta(hours=3)] 
 
 
def test_done_tasks_are_remembered_here_not_written_to_the_graph(tmp_path): 
    repo = GraphTaskRepository(PretendDriver([row("G01"), row("G02")]), tmp_path / 
"done.json") 
    repo.mark_done("G01") 
    assert [t.id for t in repo.get_pending_tasks()] == ["G02"] 
    again = GraphTaskRepository(PretendDriver([row("G01"), row("G02")]), tmp_path / 
"done.json") 
    assert [t.id for t in again.get_pending_tasks()] == ["G02"]     # still remembered after a restart