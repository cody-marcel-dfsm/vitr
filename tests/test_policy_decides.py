"""The determinism policy names the step classes whose results decide the verdict: `decides`."""

import json
import tomllib
from pathlib import Path

import pytest

from vitr import cli, mcp, steps
from vitr.canonical import read_json
from vitr.config import ConfigError, parse
from vitr.errors import VitrError
from vitr.init import STARTER

from helpers import Project, ScriptedEngine, proposal_answer, review_answer


def _parse(policy):
    return parse(Path("."), {"project": {"name": "x"}, "change_classes": {"docs": {}},
                             "code": {"include": ["src/**"]}, "policy": policy})


@pytest.fixture
def project():
    sample = Project()
    yield sample
    sample.close()


def _approved_spec(project):
    config = project.config()
    with ScriptedEngine(proposal_answer()).patch():
        result = steps.propose(config, "Add subtraction to the app.", "claude")
    project.commit("spec")
    return config, result


def test_policy_reads_decides():
    config = _parse({"build": {"allow": ["deterministic", "model"], "decides": ["deterministic", "model"]}})
    policy = config.policy("build")
    assert policy.decides == ("deterministic", "model")
    assert not hasattr(policy, "gate")


def test_decides_must_be_subset_of_allow():
    with pytest.raises(ConfigError, match="decides must be a subset of allow"):
        _parse({"build": {"allow": ["deterministic"], "decides": ["model"]}})


def test_retired_gate_key_fails_plainly():
    with pytest.raises(ConfigError) as caught:
        _parse({"build": {"allow": ["deterministic"], "gate": ["deterministic"]}})
    message = str(caught.value)
    assert "[policy.build]" in message and "'gate'" in message
    assert "allow, decides, change_classes and require" in message


def test_unknown_policy_key_fails_plainly():
    with pytest.raises(ConfigError, match=r"\[policy.build\] has unknown key 'blocks'"):
        _parse({"build": {"allow": ["deterministic"], "decides": ["deterministic"], "blocks": ["model"]}})


def test_non_deciding_rejection_exits_zero():
    rejected = {"status": "COMPLETE", "verdict": "REJECTED"}
    assert steps.exit_code({**rejected, "decides": False}) == steps.EXIT_APPROVED
    assert steps.exit_code({**rejected, "decides": True}) == steps.EXIT_REJECTED


def test_review_result_and_receipt_carry_decides(project):
    config, proposed = _approved_spec(project)
    with ScriptedEngine(review_answer()).patch():
        result = steps.review(config, Path(proposed["spec"]), "HEAD", "", "claude")
    assert result["verdict"] == "APPROVED"
    assert result["decides"] is True and "gate" not in result
    receipt = read_json(Path(result["receipt"]))
    assert receipt["kind"] == "vitr-receipt/1"
    assert receipt["decides"] is True and "gate" not in receipt


def test_propose_result_carries_decides(project):
    _, result = _approved_spec(project)
    assert result["status"] == "COMPLETE"
    assert isinstance(result["decides"], bool) and "gate" not in result


def test_review_assembled_by_an_earlier_vitr_fails_plainly(project):
    config, proposed = _approved_spec(project)
    assembled = steps.assemble_review(config, Path(proposed["spec"]))
    pending = Path(config.state) / "runs" / assembled["run"] / "pending.json"
    record = json.loads(pending.read_text())
    record["inputs"]["gate"] = record["inputs"].pop("decides")
    pending.write_text(json.dumps(record))
    outcome = {"status": "COMPLETE", "answer": review_answer(), "model": None}
    with pytest.raises(VitrError, match="assemble it again"):
        steps.complete_review(config, assembled["run"], {None: outcome})


def test_starter_config_uses_decides():
    data = tomllib.loads(STARTER.format(name="sample"))
    for table in data["policy"].values():
        assert "decides" in table and "gate" not in table
    config = parse(Path("."), data)
    assert config.policy("build").decides == ("deterministic",)
    assert config.policy("implementation").decides == ("deterministic", "model")


def test_check_descriptions_do_not_say_gate():
    parser = cli._parser()
    commands = next(a for a in parser._actions if a.dest == "command")
    help_text = next(a.help for a in commands._choices_actions if a.dest == "check")
    tool = next(t for t in mcp.TOOLS if t["name"] == "check")
    for text in (help_text, tool["description"]):
        assert "gate" not in text.lower()
        assert "range" in text
