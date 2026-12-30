"""Run python hermes_ab.py ./serving-probe --pairs 20 > results.json.

The external probe takes one JSON request on stdin (variant, group, pair, seed).
It selects the verified Serving artifact, prepares an independent synthetic
session from the same seed and returns one JSON object with monotonic timestamps
in ms within each clock domain. Use the last generate end, never a sum of spans.
fixture must identify the identical engine/model/tools/history/limits/storage
and output controls across both variants per group. sha identifies loaded code.
Run only against isolated personal fixtures. No retries or raw trace output.
"""

import argparse
import json
import math
import subprocess
from collections import Counter

GROUPS = ("cold", "warmup", "warm_new", "resume")
INTERVALS = {
    "prepare": ("dispatch", "pre_api_request"),
    "tail": ("last_generate_end", "execution_end"),
    "first_content": ("gateway_start", "gateway_first_content"),
    "model": ("last_generate_start", "last_generate_end"),
    "end_to_end": ("request_start", "request_end"),
}


def measure(row):
    values = {}
    for name, (start, end) in INTERVALS.items():
        value = row[end] - row[start]
        if not math.isfinite(value) or value < 0:
            raise ValueError("invalid interval")
        values[name] = value
    return values


def summarize(samples):
    result = {}
    for metric in INTERVALS:
        result[metric] = {}
        for percentile in (50, 95):
            stats = {}
            for variant, rows in samples.items():
                values = sorted(row[metric] for row in rows)
                stats[variant] = values[math.ceil(len(values) * percentile / 100) - 1] if values else None
            a, b = stats["baseline"], stats["candidate"]
            delta = b - a if a is not None and b is not None else None
            stats["delta_ms"] = delta
            stats["change_pct"] = delta * 100 / a if delta is not None and a else None
            result[metric][f"p{percentile}"] = stats
    return result


def run(probe, pairs, seed):
    report = {}
    versions = {}
    for group in GROUPS:
        samples = {"baseline": [], "candidate": []}
        errors = {variant: Counter() for variant in samples}
        fixture = None
        for pair in range(pairs):
            for variant in list(samples)[:: -1 if pair % 2 else 1]:
                request = dict(group=group, variant=variant, pair=pair, seed=seed + pair)
                try:
                    row = probe(request)
                    values = measure(row)
                    sha = row["sha"]
                    if not sha or not row["fixture"] or sha != versions.get(variant, sha):
                        raise ValueError("missing or changed artifact")
                    if fixture is not None and fixture != row["fixture"]:
                        raise ValueError("fixture drift")
                    if sha in versions.values() and variant not in versions:
                        raise ValueError("same artifact")
                    fixture = row["fixture"]
                    versions[variant] = sha
                    samples[variant].append(values)
                except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, OverflowError) as exc:
                    errors[variant][type(exc).__name__] += 1
        counts = {key: len(rows) for key, rows in samples.items()}
        report[group] = dict(
            valid=counts, insufficient=min(counts.values()) < 20, errors=errors, metrics_ms=summarize(samples)
        )
    return dict(versions=versions, groups=report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("probe")
    parser.add_argument("--pairs", type=int, default=20)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("positive pair count required")

    def probe(request):
        response = subprocess.run(
            [args.probe], input=json.dumps(request), text=True, capture_output=True, check=True, timeout=600
        )
        return json.loads(response.stdout)

    result = run(probe, args.pairs, args.seed)
    print(json.dumps(result, indent=2))
    if any(not all(group["valid"].values()) for group in result["groups"].values()):
        raise SystemExit("missing valid samples for one or more groups")


if __name__ == "__main__":
    main()
