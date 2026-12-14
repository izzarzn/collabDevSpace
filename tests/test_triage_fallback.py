from __future__ import annotations

from test_triage import reject, to_preview

from harness.triage_fallback import TriageFallback


def test_fallback_routes_feedback_the_agent_left_waiting(engine, people):
    engine.pipeline.remediation.fallback_seconds = 60
    now = [0.0]
    router = TriageFallback(engine, clock=lambda: now[0])
    run_id = to_preview(engine, people)
    reject(engine, people, run_id, "Fix the spacing")
    assert engine.agent_view(run_id)["current_agent"] == "triage"
    assert router.process(run_id) is None
    now[0] = 59
    assert router.process(run_id) is None
    now[0] = 60
    result = router.process(run_id)
    assert (result["moved_to"], result["routed_by"]) == ("build", "harness")
    assert result["routes"][0]["reason"] == "Not routed within 60s: default level."


def test_fallback_never_routes_escalated_or_paused_runs(engine, people):
    engine.pipeline.remediation.fallback_seconds = 1
    now = [0.0]
    router = TriageFallback(engine, clock=lambda: now[0])
    run_id = to_preview(engine, people)
    reject(engine, people, run_id, "Fix the spacing")
    engine.pause(people["asha"], run_id)
    now[0] = 10
    assert router.process(run_id) is None
    engine.unpause(people["asha"], run_id)
    engine.escalate(people["asha_agent"], run_id, "Stuck")
    assert router.process(run_id) is None
    assert engine.store.get_run(run_id)["status"] == "escalated"


def test_fallback_off_waits_for_the_triage_agent(engine, people):
    router = TriageFallback(engine, clock=lambda: 1e9)
    run_id = to_preview(engine, people)
    reject(engine, people, run_id, "Fix the spacing")
    assert router.process(run_id) is None
    assert engine.store.get_run(run_id)["status"] == "triage"
