"""Put a small sample knowledge graph into YOUR OWN local Neo4j, shaped like the team's contract. 
Use it until Component 3 is ready. Run it again any time: it first removes the old sample. 
Never run it against the team's shared database. 
 Usage:  python data/seed_graph.py 
""" 
import sys 
from datetime import datetime, timedelta 
from pathlib import Path 
 
sys.path.append(str(Path(__file__).resolve().parent.parent))     # so "app" can be found 
 
from app.config import NEO4J_PASSWORD, NEO4J_URI, NEO4J_USER    # noqa: E402 
from app.graph import connect                                    # noqa: E402 
 
now = datetime.now().astimezone().replace(second=0, microsecond=0) 
 
 
def at(**offset): 
    """A time relative to now, as text with the time zone, e.g. at(hours=5).""" 
    return (now + timedelta(**offset)).isoformat() 
 
 
PEOPLE = [ 
    {"id": "P1", "name": "Dr. Perera", "important": True}, 
    {"id": "P2", "name": "Kasun", "important": False}, 
    {"id": "P3", "name": "Nimal", "important": False}, 
] 
MEETINGS = [ 
    {"id": "M1", "title": "Supervisor meeting", "start": at(hours=5)}, 
    {"id": "M2", "title": "Team integration session", "start": at(hours=30)}, 
] 
TASKS = [  # id, title, deadline, priority, status, what was said 
    ("G01", "Send progress report to Dr. Perera", at(hours=20), "normal", "pending", "I'll send you the progress report before tomorrow's meeting."), 
    ("G02", "Finish the graph contract", at(days=2), "low", "pending", "I'll finish the graph contract by Monday."), 
    ("G03", "Connect Component 4 to the graph", at(days=3), "normal", "pending", None), 
    ("G04", "Prepare integration demo", at(days=4), "normal", "pending", None), 
    ("G05", "Book meeting room", at(minutes=50), "low", "pending", "Can someone book the room? OK, I'll do it."), 
    ("G06", "Renew library books", at(hours=6), "normal", "pending", None), 
    ("G07", "Review Kasun's code", at(hours=2, minutes=30), "normal", "pending", "I'll review your code today."), 
    ("G08", "Pay hostel fee", at(minutes=40), "high", "pending", None), 
    ("G09", "Submit ethics form", at(days=1), "high", "done", None), 
    ("G10", "Reply to Dr. Perera's email", at(hours=23), "low", "pending", None), 
] 
BLOCKS = [("G02", "G03"), ("G02", "G04")]                 # G02 must be finished before G03 and G04 
INVOLVES = [("G01", "P1"), ("G07", "P2"), ("G10", "P1"), ("G02", "P3")] 
RELATED_TO = [("G01", "M1"), ("G10", "M1"), ("G04", "M2")] 
 
driver = connect(NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD) 
driver.verify_connectivity() 
driver.execute_query("MATCH (n) WHERE n.sample = true DETACH DELETE n") 
driver.execute_query( "UNWIND $people AS p CREATE (:Person {id: p.id, name: p.name, important: p.important, sample: true})", people=PEOPLE) 
driver.execute_query("UNWIND $meetings AS m CREATE (:Meeting {id: m.id, title: m.title, start: datetime(m.start), sample: true})", meetings=MEETINGS) 
driver.execute_query( """UNWIND $tasks AS t CREATE (:Task {id: t[0], title: t[1], deadline: datetime(t[2]), priority: t[3], status: t[4], source_sentence: t[5], sample: true})""", tasks=[list(task) for task in TASKS]) 
driver.execute_query( "UNWIND $pairs AS pair MATCH (a:Task {id: pair[0]}) MATCH (b:Task {id: pair[1]}) CREATE (a)-[:BLOCKS]->(b)", pairs=BLOCKS) 
driver.execute_query( "UNWIND $pairs AS pair MATCH (t:Task {id: pair[0]}) MATCH (p:Person {id: pair[1]}) CREATE (t)-[:INVOLVES]->(p)", pairs=INVOLVES) 
driver.execute_query("UNWIND $pairs AS pair MATCH (t:Task {id: pair[0]}) MATCH (m:Meeting {id: pair[1]}) CREATE (t)-[:RELATED_TO]->(m)", pairs=RELATED_TO) 
driver.close() 
print(f"Sample graph saved: {len(PEOPLE)} people, {len(MEETINGS)} meetings, {len(TASKS)} tasks") 