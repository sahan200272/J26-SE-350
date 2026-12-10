from datetime import datetime, timedelta, timezone

from app.database import Database
from app.engine import check_tasks
from app.tasks import Task
from app.urgency import graph_boost


NOW = datetime(2026, 10, 15, 10, 0, tzinfo=timezone.utc)


def task(priority="normal", hours_left=20, **graph_facts):
    return Task(
        id="G01",
        title="Send progress report",
        priority=priority,
        deadline=NOW + timedelta(hours=hours_left),
        **graph_facts
    )


def test_no_graph_facts_means_no_change():
    boosted, note = graph_boost(task(), NOW)
    assert boosted.priority == "normal" and note is None


def test_one_point_is_not_enough():
    boosted, note = graph_boost(task(important_people=1), NOW)
    assert boosted.priority == "normal" and note is None


def test_important_person_and_meeting_soon_raise_by_one_level():
    boosted, note = graph_boost(
        task(
            important_people=1,
            meeting_starts=[NOW + timedelta(hours=5)]
        ),
        NOW
    )
    assert boosted.priority == "high"
    assert note == (
        "priority raised from normal to high: "
        "involves someone important, related meeting in 5 h"
    )


def test_blocking_two_tasks_is_enough_on_its_own():
    boosted, note = graph_boost(task(priority="low", blocks=2), NOW)
    assert boosted.priority == "normal"
    assert "blocks 2 other tasks" in note


def test_meetings_in_the_past_or_far_away_do_not_count():
    old_and_far = [NOW - timedelta(hours=1), NOW + timedelta(hours=30)]
    boosted, _ = graph_boost(
        task(important_people=1, meeting_starts=old_and_far),
        NOW
    )
    assert boosted.priority == "normal"


def test_never_raised_to_critical():
    boosted, note = graph_boost(
        task(priority="high", blocks=5, important_people=1),
        NOW
    )
    assert boosted.priority == "high" and note is None


class ListRepository:
    def __init__(self, tasks):
        self.tasks = tasks

    def get_pending_tasks(self):
        return self.tasks


def test_boost_makes_the_engine_remind_earlier_and_say_why():
    db = Database(":memory:")

    plain = task(hours_left=20)          # normal: reminder 3 hours before, so nothing yet
    assert check_tasks(ListRepository([plain]), db, NOW) == []

    linked = task(
        hours_left=20,
        important_people=1,
        meeting_starts=[NOW + timedelta(hours=5)],
        source_sentence="I'll send you the report before the meeting."
    )

    sent = check_tasks(ListRepository([linked]), db, NOW)     # now high: reminder 24 hours before

    assert sent == [
        'Reminder: Send progress report is due in 20 hours '
        '(you said: "I\'ll send you the report before the meeting.")'
    ]

    assert "priority raised from normal to high" in db.history()[0]["reason"]