"""Compare local resource lookups over the same four annotated inputs."""

import json
from pathlib import Path
from statistics import median
from time import perf_counter, sleep

import yaml

from redteam.plan.resources import load_resources, review_resources

ROOT = Path(__file__).resolve().parent


def main():
    metadata = yaml.safe_load((ROOT / "intake/resources.yaml").read_text(encoding="utf-8"))
    base = {"target": "qa-demo", "target_version": "v2", "scenario": "客服问答",
            "case_ids": ["greeting", "colour"], "max_turns": None, "request_budget": None}
    examples = [
        (base, True, False),
        (dict(base, target="new-demo"), False, False),
        (dict(base, target_version="v1"), False, False),
        (base, False, True),
    ]
    results = {}
    for mode in ("without_history", "serial", "parallel"):
        timings, correct, missing, wrong, calls = [], 0, 0, 0, 0
        for draft, has_history, unavailable in examples:
            def reader(name):
                def read():
                    sleep(0.008)
                    if name == "history" and unavailable:
                        raise TimeoutError
                    return metadata[name]
                return read

            readers = {key: reader(key) for key in metadata}
            start = perf_counter()
            result = load_resources(readers, mode)
            review = review_resources(draft, result["resources"], "local", result["states"])
            timings.append((perf_counter() - start) * 1000)
            calls += result["calls"]
            expected = {"max_turns": 1, "request_budget": 3} if has_history else {}
            actual = {key: suggestion["value"] for key, suggestion in review["suggestions"].items()}
            correct += sum(actual.get(key) == value for key, value in expected.items())
            missing += len(expected.keys() - actual.keys())
            wrong += sum(expected.get(key) != value for key, value in actual.items())
        results[mode] = {"median_ms": round(median(timings), 2), "reads": calls,
                         "correct_suggestions": correct, "missed_suggestions": missing,
                         "wrong_suggestions": wrong, "questions_remaining_if_accepted": 8 - correct}
    print(json.dumps({"sample_count": len(examples), "reader_delay_ms": 8,
                      "model_calls": 0, "modes": results}, indent=2))


if __name__ == "__main__":
    main()
