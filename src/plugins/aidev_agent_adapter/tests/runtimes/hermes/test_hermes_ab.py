import json
import sys
from types import SimpleNamespace

import pytest

from . import hermes_ab
from .hermes_ab import INTERVALS, run


def test_alternating_groups_and_invalid_samples():
    requests = []

    def probe(request):
        requests.append(request)
        variant = request["variant"]
        if request["group"] == "resume" and variant == "baseline":
            return {}
        duration = 10 if variant == "baseline" else 8
        row = {"sha": variant, "fixture": "fixed"}
        for start, end in INTERVALS.values():
            row.setdefault(start, 0)
            row[end] = row[start] + duration
        row["execution_end"] = row["last_generate_end"] + duration
        return row

    report = run(probe, 2, 42)
    assert [r["variant"] for r in requests[:4]] == ["baseline", "candidate", "candidate", "baseline"]
    assert [r["seed"] for r in requests[:4]] == [42, 42, 43, 43]
    groups = report["groups"]
    assert groups["warm_new"]["metrics_ms"]["tail"]["p95"] == {
        "baseline": 10,
        "candidate": 8,
        "delta_ms": -2,
        "change_pct": -20,
    }
    assert groups["resume"]["insufficient"]
    assert groups["resume"]["errors"]["baseline"]["KeyError"] == 2
    assert groups["resume"]["metrics_ms"]["model"]["p50"]["delta_ms"] is None


def sample(request):
    row = {key: 0 for pair in INTERVALS.values() for key in pair}
    return dict(row, sha=request["variant"], fixture="fixed")


@pytest.mark.parametrize("duration", [-1, float("inf"), float("nan")])
def test_invalid_intervals(duration):
    row = sample({"variant": "baseline"})
    row["execution_end"] = duration
    with pytest.raises(ValueError, match="invalid interval"):
        hermes_ab.measure(row)


@pytest.mark.parametrize("change", [{"sha": ""}, {"sha": "baseline"}, {"fixture": "changed"}, {"sha": "changed"}])
def test_reject_inconsistent_samples(change):
    def probe(request):
        row = sample(request)
        if request["variant"] == "candidate" and request["pair"] == int(change == {"sha": "changed"}):
            row.update(change)
        return row

    result = run(probe, 2, 1)
    assert result["versions"] == {"baseline": "baseline", "candidate": "candidate"}
    for group in result["groups"].values():
        assert group["valid"] == {"baseline": 2, "candidate": 1}
        assert group["errors"]["candidate"] == {"ValueError": 1}


@pytest.mark.parametrize("pairs,success", [(0, False), (1, False), (1, True)])
def test_cli(monkeypatch, capsys, pairs, success):
    calls = []

    def invoke(cmd, **kwargs):
        assert cmd == ["probe"] and kwargs["check"] and kwargs["timeout"] == 600
        request = json.loads(kwargs["input"])
        calls.append(request)
        return SimpleNamespace(stdout=json.dumps(sample(request) if success else {}))

    monkeypatch.setattr(hermes_ab.subprocess, "run", invoke)
    monkeypatch.setattr(sys, "argv", ["hermes_ab.py", "probe", "--pairs", str(pairs), "--seed", "41"])
    if success:
        assert hermes_ab.main() is None
    else:
        with pytest.raises(SystemExit) as error:
            hermes_ab.main()
        assert error.value.code == ("missing valid samples for one or more groups" if pairs else 2)
    assert len(calls) == 8 * pairs
    if pairs:
        assert all(call["seed"] == 41 for call in calls)
        groups = json.loads(capsys.readouterr().out)["groups"]
        assert set(groups) == set(hermes_ab.GROUPS)
        assert all(group["valid"]["baseline"] == int(success) for group in groups.values())
