"""One-time: give the agents that existed before the ontology their capability classes (latest version only, and
only where none are set). Usage: .venv/bin/python scripts/backfill_capabilities.py [path/to/agent_factory.db ...]"""

import json
import sqlite3
import sys

CAPABILITIES = {
    "agt_researcher": ["WebResearch"],
    "agt_engineer": ["Programming"],
    "agt_data_analyst": ["DataAnalysis", "DataGeneration"],
    "agt_writer": ["TechnicalWriting", "BusinessWriting"],
    "agt_reviewer": ["ReviewWork"],
    "agt_repo_engineer": ["RepositoryChange"],
    "agt_dd8e17d765": ["Localization"],  # Marketing Localizer
    "agt_00ea81ced7": ["Poetry"],  # Poet
    "agt_01ebbdeb5c": ["MealPlanning"],  # Menu Agent
    "agt_c003b63fc5": ["GroceryPlanning"],  # Grocery Agent
}

for path in sys.argv[1:] or ["data/agent_factory.db"]:
    con = sqlite3.connect(path)
    cols = {r[1] for r in con.execute("PRAGMA table_info(agent_versions)")}
    if "capability_classes" not in cols:
        con.execute("ALTER TABLE agent_versions ADD COLUMN capability_classes JSON")
    n = 0
    for agent_id, caps in CAPABILITIES.items():
        n += con.execute(
            "UPDATE agent_versions SET capability_classes = ? WHERE agent_id = ? AND capability_classes IS NULL AND "
            "version = (SELECT latest_version FROM agents WHERE id = ?)", (json.dumps(caps), agent_id, agent_id)).rowcount
    con.commit()
    con.close()
    print(f"{path}: {n} agents updated")
