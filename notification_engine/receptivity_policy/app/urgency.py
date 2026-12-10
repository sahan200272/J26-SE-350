"""Graph-aware urgency: use what the knowledge graph knows to decide if a task matters
more than its label says."""
from datetime import timedelta

LEVELS = ["low", "normal", "high", "critical"]
MEETING_WINDOW = timedelta(hours=24)       # a related meeting within this time makes a
                                           # task more urgent


def urgency_points(task, now):
    """Score the task from graph facts. Returns (points, reasons in plain words)."""
    points, reasons = 0, []

    if task.blocks:
        points += min(task.blocks, 2)                      # at most 2 points, however
                                                           # many it blocks
        reasons.append(
            f"blocks {task.blocks} other task" + ("s" if task.blocks > 1 else "")
        )

    if task.important_people:
        points += 1
        reasons.append("involves someone important")

    upcoming = [
        start for start in task.meeting_starts
        if now < start <= now + MEETING_WINDOW
    ]

    if upcoming:
        points += 1
        hours = round((min(upcoming) - now).total_seconds() / 3600)
        reasons.append(
            f"related meeting in {hours} h"
            if hours >= 1
            else "related meeting within the hour"
        )

    return points, reasons


def graph_boost(task, now):
    """Raise a low or normal task by one level when it scores 2 or more points.

    Returns (task, note). The note explains the change, or is None when nothing changed.
    The boost never goes up to critical: critical breaks quiet hours, so only a person
    sets it.
    """
    points, reasons = urgency_points(task, now)

    if points < 2 or task.priority not in ("low", "normal"):
        return task, None

    new_priority = LEVELS[LEVELS.index(task.priority) + 1]
    note = (
        f"priority raised from {task.priority} to {new_priority}: "
        + ", ".join(reasons)
    )

    return task.model_copy(update={"priority": new_priority}), note