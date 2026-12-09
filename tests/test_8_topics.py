"""Tests for scripts/8_topics.py."""

import importlib

import common
from topics import zizmor

topics = importlib.import_module("8_topics")


def test_every_topic_answers_every_repo_of_the_committed_scan():
    """So that a topic reading a fact step 2 does not keep fails here, and not in the daily update."""
    scan = common.load_json(common.OUTPUT / "scan.json")
    inventory = common.load_json(common.OUTPUT / "jupyter_repos.json")
    repos = {repo["full_name"]: repo for repo in inventory["repos"]}
    assert len(topics.answer(repos, scan, inventory["fetched_on"])) == len(topics.TOPICS) * len(scan)
    assert len({topic.id for topic in topics.TOPICS}) == len(topics.TOPICS)


def test_a_rerun_on_the_same_day_replaces_that_days_numbers_and_a_new_day_adds_a_line(tmp_path, monkeypatch):
    monkeypatch.setattr(topics, "OUTPUT", tmp_path)
    monkeypatch.setattr(topics, "HISTORY", tmp_path / "topics_history.json")
    monkeypatch.setattr(topics, "COVERAGE", tmp_path / "security_policy_history.json")
    monkeypatch.setattr(topics, "ATTESTATIONS", tmp_path / "attestations_history.json")
    monkeypatch.setattr(topics, "TOPICS", [zizmor.TOPIC])
    repo = {"workflows": {"count": 1}, "mentions": {}}
    for day, scan in (("2026-11-01", {"a": repo}), ("2026-11-01", {"a": repo, "b": repo}), ("2026-11-02", {"a": repo})):
        common.save_json(tmp_path / "scan.json", scan)
        common.save_json(
            tmp_path / "jupyter_repos.json", {"fetched_on": day, "repos": [{"full_name": n} for n in scan]}
        )
        topics.main()
    history = common.load_json(tmp_path / "topics_history.json")
    assert {day: counts["zizmor"]["missing"] for day, counts in history.items()} == {"2026-11-01": 2, "2026-11-02": 1}
    assert len(common.load_json(tmp_path / "topics.json")["results"]) == 1


def test_policy_coverage_counts_a_repo_with_its_own_file_or_its_orgs():
    scan = {"a/.github": {"security_policy": {"path": "SECURITY.md"}}, "b/own": {"security_policy": {"path": "x"}}}
    names = ["a/lib", "b/own", "b/other"]
    assert topics.policy_coverage(names, scan) == {"covered": 2, "repos": 3}


def test_attestation_count_counts_one_registry_and_splits_it():
    token_workflows = {"content": {"workflows": {"secrets": ["PYPI_TOKEN"]}}}
    repo = {
        **token_workflows,
        "packages": [
            {"system": "PYPI", "attested": True},
            {"system": "PYPI", "attested": False},
            {"system": "PYPI", "attested": False, "archived": True},
            {"system": "NPM", "attested": True, "trusted_publishing": True},
            {"system": "NPM", "attested": True, "trusted_publishing": False},
            {"system": "NPM", "attested": True, "trusted_publishing": True, "deprecated": True},
        ],
    }
    assert topics.attestation_count([repo], "PYPI") == {"attested": 1, "packages": 2, "token": 1}
    assert topics.attestation_count([repo], "NPM") == {"attested": 2, "packages": 2, "trusted": 1}
