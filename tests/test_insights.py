"""Tests for docs/insights.py, which writes the site's pages."""

import re
from collections import Counter

import insights


def test_plain_keeps_text_from_repos_from_becoming_html_or_markdown():
    assert insights.plain("<script>") == "\\<script\\>"
    assert insights.plain("{{ repos }}") == "\\{\\{ repos \\}\\}"
    assert insights.plain("[click](evil)") == "\\[click\\]\\(evil\\)"  # a link the model was tricked into writing


def test_summary_sentence_reads_as_one_sentence_and_links_its_counts():
    counts = {"repos": 35, "packaged": 6, "boundaries": 1, "services": 0}
    sentence = insights.summary_sentence("[github.com/jupyter-book](https://github.com/jupyter-book)", counts)
    assert re.sub(r"<[^>]+>", "", sentence) == (
        "[github.com/jupyter-book](https://github.com/jupyter-book) has 35 public repositories: "
        "6 publish a package and 1 is a security boundary."
    )
    assert '<a href="?has=security%20boundary#repositories">1</a>' in sentence


def test_a_table_writes_its_cells_for_the_page_and_its_values_for_the_download(tmp_path, monkeypatch):
    monkeypatch.setattr(insights, "GENERATED", tmp_path)
    table = insights.Table(
        ["repo", "organization", "downloads/month"],
        [["o/r", "o", 1234]],
        [["[o\\/r](/orgs/o/r.md)", "[o](/orgs/o.md)", "1,234"]],
    )
    table.without_org().write("o-repos")
    assert (tmp_path / "o-repos.csv").read_text() == 'repo,downloads/month\n[o\\/r](/orgs/o/r.md),"1,234"\n'
    assert (tmp_path / "downloads" / "o-repos.csv").read_text() == "repo,downloads/month\no/r,1234\n"


def make_data(*repos):
    """A Data with just these repos, instead of everything in output/."""
    data = insights.Data.__new__(insights.Data)
    data.repos = {repo["full_name"]: repo for repo in repos}
    data.conda_month = "2026-10"
    return data


def make_repo(full_name, packages, boundary=None):
    org = full_name.split("/")[0]
    return {
        "full_name": full_name,
        "org": org,
        "owner": None,
        "packages": [
            {
                "system": system,
                "name": name,
                "downloads_last_month": downloads,
                "dependents": dependents,
                "last_published": "2026-10-20",
            }
            for system, name, downloads, dependents in packages
        ],
        "classification": {"kind": "package", "security_boundary": boundary},
    }


def test_registry_url_keeps_the_scope_of_an_npm_package_readable():
    assert insights.registry_url("NPM:@lumino/coreutils") == "https://www.npmjs.com/package/@lumino/coreutils"
    assert insights.registry_url("PYPI:jupyter_core") == "https://pypi.org/project/jupyter_core/"


def test_published_lists_one_registry_most_downloaded_first():
    data = make_data(
        make_repo("jupyterlab/lumino", [("NPM", "@lumino/coreutils", 5, 1), ("NPM", "@lumino/algorithm", 9, 1)]),
        make_repo("jupyter/notebook", [("PYPI", "notebook", 7, 3), ("NPM", "@jupyter-notebook/app", None, None)]),
    )
    assert [(repo, p["name"]) for repo, p in insights.published(data, "NPM")] == [
        ("jupyterlab/lumino", "@lumino/algorithm"),
        ("jupyterlab/lumino", "@lumino/coreutils"),
        ("jupyter/notebook", "@jupyter-notebook/app"),  # unknown downloads come last
    ]
    assert [p["name"] for _, p in insights.published(data, "PYPI")] == ["notebook"]


def test_package_table_has_the_values_and_the_links_of_a_package():
    data = make_data(make_repo("jupyterhub/jupyterhub", [("PYPI", "jupyterhub", 1234, 56)], "runs multi-user servers"))
    data.repos["jupyterhub/jupyterhub"]["packages"][0] |= {
        "conda_forge_name": "jupyterhub",
        "conda_forge_downloads": 78,
    }
    table = insights.package_table(data, "PYPI", ["jupyterhub/jupyterhub"])
    assert table.header[6] == "conda-forge downloads in 2026-10"
    assert table.rows == [["jupyterhub", "jupyterhub", "jupyterhub/jupyterhub", 1234, 56, "2026-10-20", 78, None, None]]
    assert table.cells == [
        [
            "[jupyterhub](https://pypi.org/project/jupyterhub/)",
            "[jupyterhub](/orgs/jupyterhub.md)",
            "[jupyterhub\\/jupyterhub](/orgs/jupyterhub/jupyterhub.md)",
            "[1,234](https://pypistats.org/packages/jupyterhub)",
            "56",
            "[2026-10-20]{.date}",
            "[78](https://anaconda.org/conda-forge/jupyterhub)",
            "",
            "",
        ]
    ]


def test_image_table_leaves_unknown_pulls_and_repository_empty():
    image = {
        "registry": "quay.io",
        "namespace": "jupyterhub",
        "name": "k8s-binderhub",
        "tag": "1.0.0",
        "pulls": None,
        "last_published": "2026-07-01",
        "repo": None,
    }
    cells = dict(zip(insights.IMAGE_HEADER, insights.image_table([image]).cells[0]))
    assert (cells["all-time pulls"], cells["repository"]) == ("", "")


def test_image_table_lists_the_most_pulled_first_and_the_images_without_pull_counts_last():
    base = {"namespace": "o", "tag": "1", "last_published": None, "repo": None}
    table = insights.image_table(
        [
            base | {"registry": "quay.io", "name": "a", "pulls": None},
            base | {"registry": "docker.io", "name": "b", "pulls": 5},
            base | {"registry": "docker.io", "name": "c", "pulls": 9},
        ]
    )
    assert [row[5] for row in table.rows] == [9, 5, None]


def test_package_summary_counts_the_packages_of_each_registry():
    data = make_data(
        make_repo("jupyterlab/lumino", [("NPM", "@lumino/coreutils", 5, 1), ("NPM", "@lumino/algorithm", 9, 1)]),
        make_repo("jupyter/notebook", [("PYPI", "notebook", 7, 3)]),
    )
    assert [row[:4] for row in insights.package_summary(data).cells] == [
        ["[PyPI](/packages/pypi.md)", 1, 1, 1],
        ["[npm](/packages/npm.md)", 2, 1, 1],
    ]


def test_sections_leave_out_empty_tables_and_the_sections_they_were_in():
    body = insights.sections("o", [], [["r"]], [], {"PyPI": [], "npm": [["p"]]}, [], by_org=False)
    headings = [line for line in body.splitlines() if line.startswith("#")]
    assert headings == ["## Repositories", "### Software", "## Packages", "### npm"]
    assert body.startswith("[Repositories (1)](#repositories) · [Packages (1)](#packages)")  # no link to "Images"
    assert "filter-by-org" not in body  # an organization's tables have no organization column to filter

    body = insights.sections("o", [], [["r"]], [["d"]], {"PyPI": [], "npm": []}, [], by_org=False)
    assert "(#" not in body  # a page with one section needs no links to its sections


def test_sections_list_the_images_without_a_subheading():
    body = insights.sections("all", [], [["r"]], [], {"PyPI": [], "npm": []}, [["i"], ["j"]], by_org=True)
    headings = [line for line in body.splitlines() if line.startswith("#")]
    assert headings == ["## Repositories", "### Software", "## Images"]
    assert body.startswith("[Repositories (1)](#repositories) · [Images (2)](#images)")
    assert ":class: sphinx-datatable filter-by-org" in body  # the images have an organization column here


def test_topic_repo_table_lists_the_most_downloaded_first_and_leaves_out_what_does_not_apply():
    data = make_data(
        make_repo("o/done", [("PYPI", "a", 9, 0)]),
        make_repo("o/missing", [("PYPI", "b", 5, 0)]),
        make_repo("o/other", [("PYPI", "c", 1, 0)]),
    )
    answers = {"o/done": "done", "o/missing": "missing", "o/other": "n/a"}
    data.results = {
        "t": {name: {"status": s, "via": [], "reason": "", "evidence": ["a b.yml"]} for name, s in answers.items()}
    }
    for repo in data.repos.values():
        repo |= {
            "content": {"commit": "c0ffee"},
            "top_package": "PYPI:x",
            "max_downloads_last_month": repo["packages"][0]["downloads_last_month"],
            "used_by": {"ci": [], "build": []},
        }
    table = insights.topic_repo_table(data, {"id": "t"})
    assert [row[0] for row in table.rows] == ["o/done", "o/missing"]
    assert "blob/c0ffee/a%20b.yml" in table.cells[0][-1]


def test_a_topic_is_finished_only_when_every_applicable_repo_is_done():
    assert insights.progress(Counter({"done": 199, "missing": 1})) == 99  # not rounded up to 100
    assert insights.progress(Counter({"done": 3, "n/a": 5})) == 100
    assert insights.progress(Counter({"n/a": 5})) == 100  # nothing to do
    assert "topic-finished" in insights.progress_cell(Counter({"done": 3}))
    assert "topic-finished" not in insights.progress_cell(Counter({"done": 199, "partial": 1}))


def test_the_topics_and_counts_of_an_owner_page_link_to_their_repos_on_the_topic_page():
    data = make_data(make_repo("o/r", []))
    data.topics = [{"id": "t", "title": "T & co", "question": "Q?"}]
    data.results = {"t": {"o/r": {"status": "done"}}}
    topic, _, _, _, done, partial, *_ = insights.topic_summary(data, ["o/r"], {"owner": "Jupyter Book"}).cells[0]
    assert topic == '<a href="../topics/t.html?owner=Jupyter%20Book#repositories">T &amp; co</a>'
    assert done == '<a href="../topics/t.html?owner=Jupyter%20Book&amp;status=done#repositories">1</a>'
    assert partial == "0"  # nothing to list


def test_the_owner_table_links_the_repos_without_an_owner_to_the_filter_on_their_owner_column():
    data = make_data(make_repo("o/r", []))
    data.results = {"t": {"o/r": {"status": "missing"}}}
    owner, _, applies, *_ = insights.topic_group_table(data, {"id": "t"}, "owner").cells[0]
    # tables.js filters on the text of the owner column of the repository table.
    assert owner == insights.owner_link(None) == "no owner"
    assert applies == '<a href="?owner=no%20owner#repositories">1</a>'


def test_a_topic_can_link_each_organization_of_its_table_by_organization():
    data = make_data(make_repo("o/r", []))
    data.results = {"t": {"o/r": {"status": "missing"}}}
    topic = {"id": "t", "org_link": ["settings", "https://github.com/organizations/{org}/settings"]}
    table = insights.topic_group_table(data, topic, "organization")
    assert (table.header[-1], table.cells[0][-1]) == (
        "settings",
        "[settings](https://github.com/organizations/o/settings)",
    )
    assert "settings" not in insights.topic_group_table(data, {"id": "t"}, "organization").header


def test_the_json_of_a_topic_has_what_jupyter_org_reads():
    data = insights.Data()
    topic = insights.topic_json(data, data.topics[0])
    assert topic.keys() >= {"updated"}
    assert topic["repos"][0].keys() >= {
        "repo",
        "owner",
        "done",
        "partial",
        "evidence",
        "commit",
        "downloads",
        "packages",
    }
    assert topic["history"][0].keys() >= {"date", "in scope", "done", "partial", "missing", "not applicable"}
    assert "not_applicable" in topic
    assert "conda_month" in topic
    assert topic["organizations"][0].keys() >= {"name", "repos", "dot_github", "security_policy", "own"}


def test_pypi_publishing_puts_a_token_before_the_tool_that_publishes():
    assert insights.pypi_publishing({"secrets": ["pypi_password"], "publishes": ["pypi"]}) == "token"
    assert insights.pypi_publishing({"secrets": ["NPM_TOKEN"], "publishes": ["jupyter_releaser"]}) == "releaser"
    assert insights.pypi_publishing({}) is None
