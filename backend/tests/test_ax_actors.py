from app import db
from app.models import Task, TaskStep


async def test_actors_report_queued_plan_steps(client):
    """Agents planned for later steps of a running task show as queued, with the agents they wait for."""
    plan = {"strategy": "sequential", "steps": [
        {"id": "t1", "agent_id": "agt_engineer", "agent_name": "Software Engineer", "depends_on": []},
        {"id": "t2", "agent_id": "agt_data_analyst", "agent_name": "Data Analyst", "depends_on": ["t1"]},
        {"id": "t3", "agent_id": "agt_writer", "agent_name": "Technical Writer", "depends_on": ["t2"]},
    ]}  # fmt: skip
    async with db.SessionLocal() as s:
        s.add(Task(id="tsk_q", requirement="r", status="running", plan=plan))
        s.add(TaskStep(task_id="tsk_q", step_id="t1", agent_id="agt_engineer", agent_version=1, instruction="i",
                       status="running"))  # fmt: skip
        s.add(Task(id="tsk_done", requirement="r", status="completed", plan=plan))
        await s.commit()

    rows = {r["agent_id"]: r for r in (await client.get("/api/ax/actors")).json()["actors"]}
    assert rows["agt_engineer"]["queued"] is None  # its step is running
    assert rows["agt_data_analyst"]["queued"] == {"task_id": "tsk_q", "step_id": "t2", "waiting_for": ["Software Engineer"]}
    assert rows["agt_writer"]["queued"]["waiting_for"] == ["Data Analyst"]
    assert rows["agt_researcher"]["queued"] is None  # not in any running task


async def test_actors_report_when_they_last_worked(client):
    from datetime import UTC, datetime

    done = datetime(2026, 10, 28, 8, 38, 36, tzinfo=UTC)
    async with db.SessionLocal() as s:
        s.add(Task(id="tsk_u", requirement="r", status="completed", started_at=done, finished_at=done))
        s.add(TaskStep(task_id="tsk_u", step_id="t1", agent_id="agt_writer", agent_version=1, instruction="i",
                       status="completed", started_at=done, finished_at=done))  # fmt: skip
        await s.commit()
    rows = {r["agent_id"]: r for r in (await client.get("/api/ax/actors")).json()["actors"]}
    assert rows["agt_writer"]["last_used"] == done.timestamp()
    assert rows["super_agent"]["last_used"] == done.timestamp()
    assert rows["agt_poet" if "agt_poet" in rows else "agt_researcher"]["last_used"] is None
