"""Tests for scripts/2_scan_repos.py."""

import importlib

scan = importlib.import_module("2_scan_repos")

WORKFLOW = """
on: [push, pull_request_target]
jobs:
  release:  # a job, not a trigger
    steps:
      - uses: pypa/gh-action-pypi-publish@release/v1
        with:
          password: ${{ secrets.PYPI_TOKEN }}
          token: ${{ secrets.GITHUB_TOKEN }}
"""


def test_declared_package_skips_private_packages_and_templates():
    assert scan.declared_package("pyproject.toml", '[project]\nname = "jupyterhub"')["name"] == "jupyterhub"
    pyproject = '[project]\nname = "jupyterhub"\nrequires-python = ">=3.10"'
    assert scan.declared_package("pyproject.toml", pyproject)["requires_python"] == ">=3.10"
    assert scan.declared_package("package.json", '{"name": "demo", "private": true}') is None
    assert scan.declared_package("setup.py", 'setup(name="{{ cookiecutter.name }}")') is None


def test_newest_tested_python_reads_matrices_and_skips_workflows_without_tests():
    matrix = 'run: pytest\nmatrix:\n  python-version: ["3.9", "3.10"]\n  include:\n    - python: "3.12"\n'
    block = 'run: pytest\npython-version:\n  - "3.11"\n  - "3.13"\n  - "pypy-3.15"\n# python-version: "3.16"'
    release = 'runs-on: ubuntu-latest\npython-version: "3.14"'
    assert scan.newest_tested_python([matrix]) == "3.12"
    assert scan.newest_tested_python([matrix, block, release]) == "3.13"
    assert scan.newest_tested_python([release]) is None


def test_summarize_workflows_finds_triggers_secrets_and_publishing():
    reviewed = "on:  # zizmor: ignore[dangerous-triggers] only labels\n  pull_request_target:"
    assert scan.summarize_workflows({"a.yml": WORKFLOW, "b.yml": reviewed, "c.yml": "on: push"}) == {
        "count": 3,
        "triggers": ["pull_request_target", "push"],
        "secrets": ["PYPI_TOKEN"],  # GITHUB_TOKEN is left out: every repo has it
        "publishes": ["pypi"],
        "pull_request_target": {"a.yml": False, "b.yml": True},
    }


def test_mentions_lists_the_files_with_a_word_and_ignores_comments_and_look_alikes():
    files = {
        "lint.yml": "steps:\n  - run: uvx zizmor .\n  - run: pre-commit run -a",
        "ci.yml": "steps:\n  - uses: zizmorcore/zizmor-action@abc  # v1\n  - uses: j178/prek-action@v1",
        "test.yml": "# zizmor is great\non: push  # zizmor: ignore[dangerous-triggers]\npaths-ignore: [.pre-commit-config.yaml]",
        "branches.yml": "branches-ignore: [pre-commit-ci-update-config]",
        ".pre-commit-config.yaml": "ci:\n  autofix_prs: false\nrepos:\n  - repo: https://github.com/pre-commit/pre-commit-hooks",
    }
    assert scan.mentions(files) == {
        "zizmor": ["ci.yml", "lint.yml"],
        "zizmor-action": ["ci.yml"],
        "pre-commit": [".pre-commit-config.yaml", "ci.yml", "lint.yml"],  # the ci: section sets up pre-commit.ci
    }


def test_chartpress_images_are_the_prefix_and_the_name_of_each_image():
    chartpress = """
charts:
  - name: jupyterhub
    imagePrefix: quay.io/jupyterhub/k8s-
    images:
      hub:
        contextPath: images/hub
      awaiter:
        imageName: quay.io/jupyterhub/k8s-image-awaiter  # an explicit name wins
  - name: no-images
"""
    assert scan.chartpress_images(chartpress) == ["quay.io/jupyterhub/k8s-hub", "quay.io/jupyterhub/k8s-image-awaiter"]
    assert scan.chartpress_images("not: [valid") == []


def test_chartpress_images_ignores_a_file_that_is_not_shaped_like_a_chartpress_file():
    for text in ("", "- hub", "charts:", "charts: [hub]", "charts: [{images: [hub]}]"):  # "" is what a symlink reads as
        assert scan.chartpress_images(text) == []
