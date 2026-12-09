"""Step 8: answer every security topic for every repo.

Each topic in scripts/topics/ reads a repo's facts from scan.json and jupyter_repos.json. The answers are one row per
repo and topic, so a new topic adds rows, not columns. It also keeps the number of repos per topic and status for each
day, to show progress.

Usage: python scripts/8_topics.py    Output: output/topics.json, output/topics_history.json,
output/security_policy_history.json,
output/attestations_history.json
"""

import json
from collections import Counter
from dataclasses import asdict

from common import OUTPUT, load_json, pypi_publishing, save_json
from topics import (
    STATUSES,
    npm_trusted_publishing,
    owner,
    pull_request_target,
    pypi_attestations,
    security_policy,
    supported_python,
    zizmor,
)

TOPICS = [
    zizmor.TOPIC,
    security_policy.TOPIC,
    pypi_attestations.TOPIC,
    npm_trusted_publishing.TOPIC,
    supported_python.TOPIC,
    owner.TOPIC,
    pull_request_target.TOPIC,
]
HISTORY = OUTPUT / "topics_history.json"
COVERAGE = OUTPUT / "security_policy_history.json"
ATTESTATIONS = OUTPUT / "attestations_history.json"


def answer(repos: dict, scan: dict, day: str) -> list[dict]:
    return [
        {"topic": topic.id, "repo": name, **asdict(topic.check(repos[name] | {"fetched_on": day}, scan))}
        for topic in TOPICS
        for name in sorted(scan)
    ]


def counts(rows: list[dict]) -> dict:
    found = {topic.id: Counter(row["status"] for row in rows if row["topic"] == topic.id) for topic in TOPICS}
    return {topic: {status: tally[status] for status in STATUSES} for topic, tally in found.items()}


def save_topics(topics: list[dict], rows: list[dict]):
    """Writes topics.json with a row per line: indented, each row would take eight lines of every diff."""
    head = json.dumps(topics, indent=2, ensure_ascii=False).replace("\n", "\n  ")
    lines = ",\n".join("    " + json.dumps(row, ensure_ascii=False) for row in rows)
    (OUTPUT / "topics.json").write_text(
        f'{{\n  "topics": {head},\n  "results": [\n{lines}\n  ]\n}}\n', encoding="utf-8"
    )


def policy_coverage(names: list[str], scan: dict) -> dict:
    """How many repos have a SECURITY.md, their own or their org's. Unlike the topic, it counts every repo."""

    def has(name):
        return bool(scan.get(name, {}).get("security_policy"))

    covered = sum(has(name) or has(f"{name.split('/')[0]}/.github") for name in names)
    return {"covered": covered, "repos": len(names)}


def attestation_count(repos: list[dict], system: str) -> dict:
    """The topic's history counts repos; this counts packages, leaving out the archived and deprecated ones.

    It also splits them: PyPI's by those not attested whose workflows publish with a token (the easy ones to fix),
    npm's by those attested with trusted publishing. Before step 3 recorded npm's attestations, trusted publishing
    from a public repo meant provenance."""
    counted = [
        (repo, package)
        for repo in repos
        for package in repo.get("packages", [])
        if package["system"] == system and not (package.get("archived") or package.get("deprecated"))
    ]
    attested = [bool(p.get("attested", p.get("trusted_publishing"))) for _, p in counted]
    result = {"attested": sum(attested), "packages": len(counted)}
    if system == "PYPI":
        result["token"] = sum(
            not done and pypi_publishing(repo["content"]["workflows"]) == "token"
            for (repo, _), done in zip(counted, attested)
        )
    else:
        result["trusted"] = sum(done and bool(p.get("trusted_publishing")) for (_, p), done in zip(counted, attested))
    return result


def main():
    scan = load_json(OUTPUT / "scan.json")
    inventory = load_json(OUTPUT / "jupyter_repos.json")
    rows = answer({repo["full_name"]: repo for repo in inventory["repos"]}, scan, inventory["fetched_on"])
    save_topics([{key: value for key, value in asdict(topic).items() if key != "check"} for topic in TOPICS], rows)

    history = load_json(HISTORY) if HISTORY.exists() else {}
    history[inventory["fetched_on"]] = counts(rows)  # a rerun on the same day replaces it
    save_json(HISTORY, dict(sorted(history.items())))

    coverage = load_json(COVERAGE) if COVERAGE.exists() else {}
    coverage[inventory["fetched_on"]] = policy_coverage([repo["full_name"] for repo in inventory["repos"]], scan)
    save_json(COVERAGE, dict(sorted(coverage.items())))

    attestations = load_json(ATTESTATIONS) if ATTESTATIONS.exists() else {}
    attestations[inventory["fetched_on"]] = {
        system.lower(): attestation_count(inventory["repos"], system) for system in ("PYPI", "NPM")
    }
    save_json(ATTESTATIONS, dict(sorted(attestations.items())))
    print(f"answered {len(TOPICS)} topics for {len(scan)} repos")


if __name__ == "__main__":
    main()
