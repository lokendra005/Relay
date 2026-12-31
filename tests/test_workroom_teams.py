import pytest

from workroom.requests import General


def test_operator_controls_the_agent_budget():
    role = dict(role="Analyst", task="Review the defects")
    args = dict(channel="general", brief="Summarize a retrospective")
    for assignments in ([], [role]*5, [role | {"command": "run"}]):
        with pytest.raises(ValueError):
            General(**args, assignments=assignments)
    assert General(**args, assignments=[role]).assignments[0].role == "Analyst"
