import json
import shutil
from pathlib import Path

import pytest
from rdflib import Graph

from app.config import config
from app.ontology import reasoner as onto
from tests.conftest import wait_task

pytestmark = pytest.mark.skipif(not (shutil.which(config.java_bin) or Path(config.java_bin).exists()),
                                reason="needs Java for the OWL reasoner")  # fmt: skip


async def _reason(client):
    return (await client.get("/api/ontology")).json()


async def test_reasoner_infers_from_skills_and_classifies(client):
    o = await _reason(client)
    assert o["consistent"] is True and o["reasoner"] == "hermit"
    agents = {a["agent_id"]: a for a in o["agents"]}
    analyst = agents["agt_data_analyst"]
    assert analyst["direct"]["DataAnalysis"] == "asserted"
    assert analyst["direct"]["CodeExecution"] == "skill:run_python"  # hasSkill o enables -> provides
    assert "DataWork" in analyst["provides"]  # subclass reasoning
    assert "Writer" in agents["agt_writer"]["types"]
    assert "Reviewer" in agents["agt_reviewer"]["types"]
    assert "SoftwareAgent" in agents["agt_engineer"]["types"] and "ToolUsingAgent" in agents["agt_engineer"]["types"]


async def test_query_relations(client):
    async def who(*caps):
        r = (await client.get("/api/ontology/query", params=[("capability", c) for c in caps])).json()
        return {q["agent_id"]: q["matches"][0]["relation"] for q in r["qualified"]}

    # The seed repository has no translator or fitness coach.
    assert await who("Translation") == {}
    assert await who("FitnessCoaching") == {}
    code = await who("CodeTranslation")
    assert code.get("agt_engineer") == "broader" and "agt_writer" not in code
    assert (await who("TechnicalWriting")).get("agt_writer") == "exact"
    assert (await who("WritingWork")).get("agt_writer") == "narrower"


async def test_closure_axiom_makes_a_domain_specialist(client):
    r = await client.post("/api/agents", json={"name": "Menu Planner", "role": "Plans menus.",
                                               "skills": [{"skill_id": "write_file"}], "capability_classes": ["MealPlanning"]})  # fmt: skip
    a = {x["agent_id"]: x for x in (await _reason(client))["agents"]}[r.json()["id"]]
    assert "FoodSpecialist" in a["types"]  # provides some FoodWork and (closure) only FoodWork

    r = await client.post("/api/agents", json={"name": "Costing Planner", "role": "Plans and costs menus.",
                                               "skills": [{"skill_id": "run_python"}], "capability_classes": ["MealPlanning"]})  # fmt: skip
    a = {x["agent_id"]: x for x in (await _reason(client))["agents"]}[r.json()["id"]]
    assert "FoodSpecialist" not in a["types"]  # run_python enables CodeExecution, outside FoodWork


async def test_disjoint_domains_make_the_ontology_inconsistent(client):
    path = onto.learned_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("@prefix : <https://agent-factory.local/ontology#> .\n@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
                    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                    ":RecipeCompiler a owl:Class ; rdfs:subClassOf :FoodWork , :SoftwareWork .\n")  # fmt: skip
    onto.ontology.invalidate()
    await client.post("/api/agents", json={"name": "Odd", "role": "x", "capability_classes": ["RecipeCompiler"]})
    o = await _reason(client)
    assert o["consistent"] is False and "inconsistent" in o["error"]


async def test_export_is_valid_rdf(client):
    for fmt, parse in (("turtle", "turtle"), ("rdfxml", "xml")):
        r = await client.get("/api/ontology/export", params={"format": fmt})
        assert r.status_code == 200
        g = Graph()
        g.parse(data=r.text, format=parse)
        assert (onto.AF.agt_writer, None, None) in g and not any("query#" in str(s) for s in g.subjects())


async def test_super_agent_matches_by_ontology(client, mock_models, gateway):
    s = (await client.get("/api/settings")).json()
    await client.put("/api/settings", json=s | {"match_strategy": "ontology"})
    cases = {"Port": (["CodeTranslation"], ["python coding"]), "fitness": (["FitnessCoaching"], ["coaching"]),
             "wine": (["WineTasting"], ["sommelier"])}

    def analyze(messages, tools, hint):
        text = messages[-1]["content"]
        assert "Capability taxonomy" in text
        req = text.split("<requirement>")[1].split("</requirement>")[0].strip()
        classes, caps = next(v for k, v in cases.items() if k in req)
        return json.dumps({"summary": req, "mode": "single", "capabilities": caps, "reasoning": "[test]",
                           "subtasks": [{"id": "t1", "description": req, "capabilities": caps, "capability_classes": classes}]})

    def design(messages, tools, hint):
        wine = "Pick a wine" in messages[-1]["content"]
        return json.dumps({"name": "Sommelier" if wine else "Fitness Coach", "role": "Coaches.", "system_prompt": "x",
                           "skills": ["write_file"], "tags": ["wine"] if wine else ["coach"], "model": None, "reasoning": "[test]",
                           "capability_classes": ["WineTasting"] if wine else ["FitnessCoaching"],
                           "new_capabilities": [{"name": "WineTasting", "parent": "FoodWork", "label": "Wine tasting",
                                                 "comment": "Choosing and pairing wine."}] if wine else []})  # fmt: skip

    gateway.mock.handlers["analyze"] = analyze
    gateway.mock.handlers["design_agent"] = design

    r = await client.post("/api/tasks", json={"requirement": "Port this Python script to Go"})
    [d] = (await wait_task(client, r.json()["id"]))["decisions"]
    assert d["ontology"]["required"] == ["CodeTranslation"]
    assert {q["agent_id"] for q in d["ontology"]["qualified"]} == {"agt_engineer"}  # the reasoner's shortlist
    assert d["action"] == "reuse" and d["agent_id"] == "agt_engineer"

    r = await client.post("/api/tasks", json={"requirement": "Make me a fitness plan"})
    [d] = (await wait_task(client, r.json()["id"]))["decisions"]
    assert d["action"] == "create" and d["ontology"]["qualified"] == [] and "no agent that provides FitnessCoaching" in d["reasoning"]
    assert (await client.get(f"/api/agents/{d['agent_id']}")).json()["capability_classes"] == ["FitnessCoaching"]

    # A kind of work the taxonomy lacks: the designed agent brings a new class, saved to learned.ttl.
    r = await client.post("/api/tasks", json={"requirement": "Pick a wine for dinner"})
    [d] = (await wait_task(client, r.json()["id"]))["decisions"]
    assert d["ontology"]["fallback"]  # WineTasting wasn't a class yet, so matching used embedding search
    assert (await client.get(f"/api/agents/{d['agent_id']}")).json()["capability_classes"] == ["WineTasting"]
    cls = {c["name"]: c for c in (await _reason(client))["classes"]}
    assert cls["WineTasting"]["learned"] and cls["WineTasting"]["parents"] == ["FoodWork"]


async def test_explain_says_why_each_agent_is_in_or_out(client):
    t = (await client.get("/api/ontology/explain", params={"capability": "CodeTranslation"})).json()
    agents = {a["agent_id"]: a for a in t["agents"]}
    assert agents["agt_engineer"]["status"] == "qualified" and agents["agt_engineer"]["matches"][0]["relation"] == "broader"
    assert agents["agt_writer"]["status"] == "excluded" and "disjoint" in agents["agt_writer"]["reason"]
    assert "unrelated kinds" in agents["agt_data_analyst"]["reason"]  # Software domain via run_python, wrong branch
    assert t["classes"]["CodeTranslation"]["parent"] == "Programming" and t["classes"]["Programming"]["domain"] == "SoftwareWork"
