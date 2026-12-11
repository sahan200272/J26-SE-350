Graph-aware urgency

## What

Integrates the Proactive Notification Engine with the team's knowledge graph using Neo4j and introduces graph-aware urgency scoring to identify tasks that require attention earlier than their original priority indicates.

The implementation introduces a `GraphTaskRepository` that retrieves pending tasks and related information from Neo4j, including task dependencies, important people, and related meetings. It also adds an urgency-scoring mechanism that evaluates these graph relationships and increases task priority when sufficient evidence indicates higher urgency.

The reminder engine now uses the graph-derived priority when evaluating reminder timing and includes the original source sentence and urgency explanation in the notification details.

The implementation maintains the team's data ownership agreement: Component 3 owns and updates the knowledge graph, while Component 4 only reads from it and stores completed task IDs locally.

## Why

The Proactive Notification Engine previously retrieved tasks from a JSON file without understanding the relationships and context surrounding each task.

However, a task's original priority label does not always represent its actual importance. For example, a normal-priority task may involve an important person, block other pending tasks, or be related to an upcoming meeting.

Integrating the knowledge graph allows the notification engine to consider these additional facts when deciding which tasks need earlier reminders.

This implementation also strengthens the integration between Components 1, 2, 3, and 4 by allowing the engine to use the original source sentence and contextual information stored in the graph.

The repository pattern allows the engine to switch between the JSON repository and Neo4j repository without changing the main reminder-processing logic. The existing Q-learning model and safety net continue to work without retraining.

## Changes

- `app/config.py` - adds environment variable loading using `python-dotenv` and centralizes Neo4j connection settings, task source selection, and the local completed-task file path.
- `app/tasks.py` - extends the existing `Task` model with four additional fields: `source_sentence`, `blocks`, `important_people`, and `meeting_starts`.
- `app/graph.py` - introduces `GraphTaskRepository` for retrieving pending tasks from Neo4j, converting graph records into validated Task objects, checking database connectivity, and locally remembering completed tasks.
- `data/seed_graph.py` - creates a sample knowledge graph containing Task, Person, and Meeting nodes with BLOCKS, INVOLVES, and RELATED_TO relationships.
- `app/urgency.py` - implements graph-aware urgency scoring and priority adjustment based on task dependencies, important people, and upcoming meetings.
- `app/engine.py` - integrates graph-aware urgency into the reminder process, includes the original source sentence in reminder messages, and adds urgency explanations to the "Why now?" reason.
- `app/web.py` - introduces a repository factory that allows the application to use either the Neo4j graph repository or the existing JSON repository, with a database connectivity check during application startup.
- `app/graph_check.py` - provides a command-line tool to inspect pending graph tasks and display their adjusted priorities and urgency explanations.
- `tests/test_graph.py` - tests graph record conversion, Neo4j date-time conversion, meeting-time handling, and local completion tracking using a pretend Neo4j driver.
- `tests/test_urgency.py` - tests graph-aware urgency scoring, priority increases, meeting-time boundaries, critical-priority protection, and integration with the reminder engine.
- `requirements.txt` - includes the new `neo4j` and `python-dotenv` dependencies.
- `.gitignore` - excludes the private `.env` file and local runtime data from Git.

### Neo4j integration and graph repository

The implementation introduces a `GraphTaskRepository` that follows the same repository interface as the existing `FakeTaskRepository`.

It retrieves pending tasks from Neo4j using Cypher queries and collects the following information:

- Pending tasks and their deadlines.
- The number of other pending tasks blocked by each task.
- The number of important people involved in each task.
- The start times of related meetings.
- The original sentence associated with the task.

The Cypher query uses `OPTIONAL MATCH` to preserve tasks even when they do not have related people, dependencies, or meetings. It also uses separate `WITH` and `count(DISTINCT ...)` operations to prevent incorrect counts caused by multiple relationships.

The repository converts the returned graph records into validated `Task` objects. It also supports Neo4j date-time values and text-based date values.

### Graph data ownership and completion tracking

The implementation follows the team's agreement that Component 3 is responsible for writing to the knowledge graph, while Component 4 only reads from it.

When a user marks a task as Done, the repository stores its task ID in `data/done_in_graph.json` instead of modifying the shared Neo4j database.

This allows completed tasks to be excluded from future pending-task retrieval while maintaining clear data ownership between components.

### Graph-aware urgency scoring

The new `app/urgency.py` module evaluates additional task context from the knowledge graph.

The scoring rules are:

- **Blocked tasks:** +1 point for each pending task being blocked, up to a maximum of 2 points.
- **Important people:** +1 point if the task involves an important person.
- **Upcoming meetings:** +1 point if the task is related to a meeting within the next 24 hours.

When a task receives 2 or more points, its priority is increased by one level.

For example:
- Low → Normal
- Normal → High

The urgency mechanism never increases a task to Critical because Critical priority affects quiet hours and should only be assigned by a person.

The `graph_boost()` function also generates a human-readable explanation for every priority increase. This makes the urgency decision explainable rather than simply changing the priority without showing why.

### Reminder engine integration

The existing reminder engine is updated to evaluate graph-aware urgency before checking reminder rules.

The adjusted priority is passed to the existing reminder rules, learner, and safety net. As a result, tasks identified as more urgent by the graph can receive reminders earlier without changing or retraining the existing Q-learning model.

The reminder message also includes the original source sentence when available.

The "Why now?" explanation includes the reason for the graph-based priority increase, helping users understand why a particular task is being reminded earlier.

Tasks retrieved from the original JSON repository continue to work as before because the additional graph fields have default values.

### Web application repository selection

The web application now supports two task sources:

- `graph` - retrieves tasks from the Neo4j knowledge graph.
- `file` - retrieves tasks from the existing JSON file.

The `make_repository()` factory function selects the appropriate repository based on `TASK_SOURCE` in the configuration.

When graph mode is enabled, the application checks the Neo4j connection during startup. This helps identify database connection or authentication problems immediately.

### Testing and verification

The implementation introduces tests that do not require a running Neo4j database.

`tests/test_graph.py` uses a pretend driver to simulate Neo4j responses and verify repository behaviour.

`tests/test_urgency.py` verifies the scoring rules, priority adjustment, and the effect of graph-aware urgency on actual reminder decisions.

The tests also verify that:
- Tasks without graph information retain their original priority.
- One urgency point is not enough to increase priority.
- Two blocked tasks can independently trigger a priority increase.
- Past meetings and meetings more than 24 hours away do not contribute points.
- A task is never automatically raised to Critical.
- Graph-aware priority changes can cause reminders to be sent earlier.
- The "Why now?" reason explains the priority increase.

## Results

The reminder engine can now retrieve pending tasks from a Neo4j knowledge graph and use their relationships and contextual information to determine urgency.

The implementation provides:

- Neo4j integration through a dedicated repository.
- Graph-based task dependency and relationship analysis.
- Explainable urgency scoring.
- Earlier reminders for tasks with sufficient graph-derived urgency.
- Original source sentence inclusion in reminder messages.
- Local completion tracking without modifying the shared graph.
- Compatibility with the existing JSON repository, reminder rules, Q-learning model, and safety net.

The Hands-on 6 guide expects the complete test suite to pass with **50 tests** (43 existing tests and 7 new urgency tests).

## How to test

Run the following commands from the `notification_engine/` project directory with the virtual environment activated.

1. Install the required dependencies:

   ```bash
   pip install neo4j python-dotenv
   ```

2. Update the requirements file:

   ```bash
   pip freeze > requirements.txt
   ```

3. Configure the local Neo4j database and add the password to `.env`:

   ```env
   NEO4J_PASSWORD=your-password-here
   ```

4. Start the local `reminders-dev` database using Neo4j Desktop.

5. Generate the sample knowledge graph:

   ```bash
   python data/seed_graph.py
   ```

   Expected output:

   ```text
   Sample graph saved: 3 people, 2 meetings, 10 tasks
   ```

6. View the sample graph in Neo4j Browser:

   ```cypher
   MATCH (n) WHERE n.sample = true RETURN n
   ```

7. Check the tasks retrieved from the graph and their urgency scores:

   ```bash
   python -m app.graph_check
   ```

8. Run the complete test suite:

   ```bash
   python -m pytest
   ```

   Expected result:

   ```text
   50 passed
   ```

9. For a clean application demonstration, reseed the graph and remove the previous local runtime data:

   ```bash
   python data/seed_graph.py
   del data\notifications.db
   del data\done_in_graph.json
   ```

10. Start the web application:

    ```bash
    python -m app.web
    ```

11. Open the application:

    ```text
    http://localhost:8000
    ```

12. Mark a task as Done and run the graph check again:

    ```bash
    python -m app.graph_check
    ```

    Verify that the completed task no longer appears in the pending-task list and that its ID is stored in `data/done_in_graph.json`.

**Important:** Run `data/seed_graph.py` only against your own local practice database, never against the team's shared Neo4j database.

## Scope and limitations

- The sample graph is intended for local development and testing. Integration with the team's shared graph depends on confirming the actual node labels, relationship types, and property names with Component 3.
- Component 4 currently reads from the graph but does not directly update task statuses in Neo4j.
- Completed task IDs are stored locally in `data/done_in_graph.json` until Component 3 provides a shared completion endpoint or agreed mechanism.
- The graph-aware urgency mechanism uses fixed scoring rules and does not retrain or replace the existing Q-learning model.
- Graph-based priority increases are limited to one level and never automatically assign Critical priority.
- Tasks without deadlines are excluded from timed reminder retrieval and can be handled by the planned morning briefing functionality.
- The sample graph and local Neo4j configuration are for development purposes. The `.env` file must never be committed to GitHub.

## Checklist

- [ ] Neo4j Python driver and python-dotenv dependencies added.
- [ ] Local Neo4j database configured.
- [ ] `.env` created and excluded from Git.
- [ ] Sample knowledge graph generator implemented.
- [ ] Neo4j connection settings added.
- [ ] Task model extended with graph-related fields.
- [ ] GraphTaskRepository implemented.
- [ ] Pending tasks retrieved using Cypher queries.
- [ ] Neo4j date-time conversion implemented.
- [ ] Local completion tracking implemented.
- [ ] Graph repository tests added.
- [ ] Graph-aware urgency scoring implemented.
- [ ] Priority increase and Critical-priority protection implemented.
- [ ] Reminder engine integrated with graph-aware urgency.
- [ ] Original source sentences included in reminder messages.
- [ ] "Why now?" explanations updated.
- [ ] Web application supports graph and JSON repositories.
- [ ] Graph connectivity checked during application startup.
- [ ] Graph inspection command implemented.
- [ ] Urgency tests added.
- [ ] Full test suite passes.
- [ ] Local runtime files and secrets excluded from Git.