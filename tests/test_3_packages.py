"""Tests for scripts/3_packages.py."""

import importlib

packages = importlib.import_module("3_packages")


def accepted(repo, package, declared, links=(), people=""):
    entry = {"name": package, "links": links, "people": people}
    return packages.reason({"full_name": repo, "name": repo.split("/")[1]}, "PYPI", entry, declared, set()) is not None


def test_a_package_belongs_to_a_repo_only_with_evidence():
    assert accepted("jupyterhub/oauthenticator", "oauthenticator", False, ["jupyterhub/oauthenticator"])
    assert accepted(
        "jupyterlab/hatch-nodejs-version", "hatch-nodejs-version", True, ["agoose77/hatch-nodejs-version"]
    )  # moved
    assert accepted("jupyter-widgets/ipywidgets", "ipywidgets", True, people="Jupyter Development Team")
    assert not accepted("jupyter/markdown", "Markdown", False, ["python-markdown/markdown"])  # same name, other project


def test_when_two_repos_declare_a_package_the_one_the_registry_links_to_wins():
    repos = {
        "o/widget": {"full_name": "o/widget", "name": "widget"},
        "o/monorepo": {"full_name": "o/monorepo", "name": "monorepo"},
    }
    candidates = {("PYPI", "widget", "o/widget"): 1, ("PYPI", "widget", "o/monorepo"): 2}
    entries = {("PYPI", "widget"): {"name": "widget", "links": ["o/widget"], "people": "Jupyter"}}

    accepted, _ = packages.pick_publishers(candidates, entries, repos, jupyter_orgs={"o"})
    assert [p["repo"] for p in accepted] == ["o/widget"]


def test_a_pypi_release_is_attested_only_if_every_file_is(monkeypatch):
    answers = {
        "https://pypi.org/pypi/a/json": {
            "info": {"version": "1.0", "requires_python": ""},
            "urls": [{"filename": "a.whl"}, {"filename": "a.zip"}],
        },
        "https://pypi.org/integrity/a/1.0/a.whl/provenance": {"attestation_bundles": []},
    }
    monkeypatch.setattr(packages, "fetch_json", lambda url, delay=0: answers.get(url))  # PyPI answers 404 otherwise
    assert packages.publishing("PYPI", "a") == {"archived": False, "attested": False, "requires_python": None}
    simple = "https://pypi.org/simple/a/?format=application/vnd.pypi.simple.v1+json"
    answers[simple] = {"project-status": {"status": "archived"}}
    assert packages.publishing("PYPI", "a")["archived"] is True
    answers["https://pypi.org/integrity/a/1.0/a.zip/provenance"] = {"attestation_bundles": []}
    assert packages.publishing("PYPI", "a")["attested"] is True


def test_npm_bulk_downloads_asks_128_names_at_a_time(monkeypatch):
    names = [f"p{i}" for i in range(129)]
    asked = []

    def fetch_json(url, delay=0):
        batch = url.rsplit("/", 1)[1].split(",")
        asked.append(len(batch))
        if len(batch) == 1:  # npm's answer for a single name
            return {"package": batch[0], "downloads": 7}
        return {name: None if name == "p3" else {"package": name, "downloads": 5} for name in batch}

    monkeypatch.setattr(packages, "fetch_json", fetch_json)
    counts = packages.npm_bulk_downloads(names)
    assert asked == [128, 1]
    assert counts["p0"] == 5 and counts["p3"] is None and counts["p128"] == 7


def test_each_download_count_is_fetched_again_once_a_week():
    previous = {"accepted": [{"system": "PYPI", "name": "traitlets", "downloads_last_month": 5}]}
    assert sum(bool(packages.reused_downloads(previous, day)) for day in range(7)) == 6


def test_conda_forge_downloads_reads_the_latest_month_and_adds_up_the_names_of_a_package(tmp_path, monkeypatch):
    import pyarrow as pa
    import pyarrow.parquet as pq

    path = tmp_path / "2026-10.parquet"
    rows = [
        ("conda-forge", "jupyter_core", 5),
        ("conda-forge", "jupyter-core", 2),
        ("anaconda", "jupyter_core", 100),
        ("conda-forge", "nbconvert", 1),
        ("conda-forge", "nbconvert-core", 3),
    ]
    pq.write_table(pa.table(dict(zip(["data_source", "pkg_name", "counts"], zip(*rows)))), path)
    asked = []

    def fetch_file(url):
        asked.append(url.rsplit("/", 1)[1])
        return path if url.endswith("2026-10.parquet") else None  # November isn't published yet

    monkeypatch.setattr(packages, "fetch_file", fetch_file)
    month, counts = packages.conda_forge_downloads(packages.date(2026, 12, 9))
    assert asked == ["2026-11.parquet", "2026-10.parquet"]
    assert (month, counts) == ("2026-10", {"jupyter-core": ("jupyter_core", 7), "nbconvert": ("nbconvert-core", 4)})
