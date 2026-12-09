"""Pages and tables for the site, generated from output/ each time Sphinx starts.

conf.py calls build(), which:
- writes CSV tables into docs/_generated/ for the pages to include, each with its plain values in downloads/,
- writes the body of the home page (docs/_generated/home.md), which has the sections of an organization page,
- writes a page per organization (docs/orgs/<org>.md) and per repository (docs/orgs/<org>/<repo>.md),
  a page per owner (docs/owners/<owner>.md) and a page per security topic (docs/topics/<topic>.md),
- writes the data of each topic page as JSON, served as topics/<topic>.json, which jupyter.org reads,
- returns the notes that the hand-written pages quote, as MyST substitutions: {{ downloads_note }}, ...

Text that comes from the repositories themselves (descriptions, labels, workflow contents) goes through
plain(), so it always shows as text and never becomes HTML, a link or a substitution.

Repositories are listed most downloaded first, then by how many other repositories run their code.
"""

import csv
import html
import json
import re
import shutil
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlencode

DOCS = Path(__file__).parent
OUTPUT = DOCS.parent / "output"
GENERATED = DOCS / "_generated"
KINDS = ["package", "application", "tooling", "deployment", "documentation", "example", "other"]
# Table rows are tinted by kind (docs/_static/custom.css); this legend explains the colors.
LEGEND = "Rows are colored by kind: " + " ".join(f"[{kind}]{{.kind-{kind} .legend}}" for kind in KINDS)
# Listed in a second table, after the software, unless they publish a package or are a security boundary.
OUT_OF_THE_WAY = {"documentation", "example"}
REGISTRY_TOKEN = re.compile(r"PYPI|TWINE|NPM", re.I)  # secret names that hold a PyPI or npm token
# How step 3 names a registry -> its name on the site, which in lower case is also the name of its page.
REGISTRIES = {"PYPI": "PyPI", "NPM": "npm"}
# These tables are not tinted by kind: that is for repo tables.
PACKAGE_HEADER = ["package", "organization", "repository", "downloads/month", "dependents", "last published"]
IMAGE_HEADER = ["image", "registry", "tag", "organization", "repository", "all-time pulls", "last published"]
STATUSES = ["done", "partial", "missing", "n/a"]  # as in scripts/topics/
NOT_APPLICABLE = "n/a"
TOPICS_NOTE = (
    "Each topic checks one practice in every repository. Open a topic to see which repositories still need work."
)
NO_ROWS = "Nothing to list."  # a csv-table without rows is an error
DOWNLOADS_NOTE = (
    "Downloads are for the last month and include CI. The conda-forge downloads of PyPI packages are for the latest"
    " month Anaconda has published."
)
IMAGES_NOTE = (
    "Only Docker Hub has pull counts; they are all-time and include CI."
    " The tag is `latest`, or the newest tag if there is no `latest`."
)

REPO_PAGE = """# {title}

{description}

{kind} · {owner} · [on GitHub](https://github.com/{name}) · scanned at commit [{commit}](https://github.com/{name}/tree/{sha}){fork}

## Reach

- **Packages:** {packages}
- **Container images:**{images}
- **Run by other repositories:** {users}
- **Live service:** {service}
- **Security boundary:** {boundary}
- **Why these labels:** {rationale} ({model})

## Security topics

{topics}

## CI and releases

- **Workflows:** {workflows}
- **Publishes:** {publishes}
- **Secrets:** {secrets}
- **Actions:** {actions}
- **Build requirements:** {build}

## Details

{details}
"""

TOPIC_PAGE = """---
html_theme.sidebar_secondary.remove: true
---

# {title}

**{question}**

{status}

{detection}

{legend}

## By owner

{owners}

## By organization

{orgs}

## Repositories

{legend_of_kinds}

{repos}

## Over time

The days the numbers changed.

{history}
"""

OWNER_PAGE = """---
html_theme.sidebar_secondary.remove: true
---

# {title}

{summary}

{body}
"""

ORG_PAGE = """---
html_theme.sidebar_secondary.remove: true
---

# {title}

{summary}

{body}

```{{toctree}}
:hidden:

{pages}
```
"""


def load(name: str):
    return json.loads((OUTPUT / name).read_text(encoding="utf-8"))


def plain(text) -> str:
    """Text shown exactly as it is: Markdown can't interpret any of it once punctuation is escaped."""
    return " ".join(re.sub(r"([!-/:-@\[-`{-~])", r"\\\1", str(text or "")).splitlines())  # any line break ends a row


def n(number) -> str:
    return "unknown" if number is None else f"{number:,}"


def grouped(count: str) -> str:
    """A number as output/repos.csv has it, with thousands separators: '55663064' -> '55,663,064'."""
    return f"{int(count):,}" if count else ""


def slug(full_name: str) -> str:
    """The page of a repo: orgs/<org>/<repo>, with "dot" in front of names like ".github"."""
    org, name = full_name.split("/")
    return f"orgs/{org}/{'dot' + name if name.startswith('.') else name}"


def link(full_name: str) -> str:
    return f"[{plain(full_name)}](/{slug(full_name)}.md)"


def org_link(org: str) -> str:
    return f"[{plain(org)}](/orgs/{org}.md)"


def owner_of(repo: dict) -> str | None:
    """Its Owner custom property, or None if it has none. "None" is the property's default value."""
    return repo["owner"] if repo["owner"] not in (None, "", "None") else None


NO_OWNER = "no owner"  # what the site shows for a repo without one, the same everywhere


def owner_link(owner: str | None) -> str:
    if not owner or owner in ("None", NO_OWNER):
        return NO_OWNER
    return f"[{plain(owner)}](/owners/{owner_slug(owner)}.md)"


def owner_slug(owner: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", owner.lower()).strip("-")


def links(full_names) -> str:
    return ", ".join(link(name) for name in full_names)


def registry_url(key: str) -> str:
    """'PYPI:jupyterhub' -> the page of jupyterhub on PyPI."""
    system, name = key.split(":", 1)
    if system == "PYPI":
        return f"https://pypi.org/project/{quote(name, safe='')}/"
    return f"https://www.npmjs.com/package/{quote(name, safe='@/')}"


def package(top: str | None) -> str:
    """'PYPI:jupyterhub' -> the Python logo and a link to jupyterhub on PyPI (the npm logo for npm)."""
    if not top:
        return ""
    system, name = top.split(":", 1)
    icon = "fa-python" if system == "PYPI" else "fa-npm"  # the logo is drawn by the theme's Font Awesome
    return f"[]{{.fa-brands .{icon}}} [{plain(name)}]({registry_url(top)})"


def image_cell(ref: str | None) -> str:
    """'docker.io/jupyterhub/jupyterhub' -> the container logo and a link to the image on its registry."""
    if not ref:
        return ""
    registry, path = ref.split("/", 1)
    return f"[]{{.fa-brands .fa-docker}} {image_link(registry, path)}"


def stats(top: str | None, count: str) -> str:
    """A download count that links to its history: pypistats.org for PyPI, npm-stat.com for npm."""
    if not top or not count:
        return count
    system, name = top.split(":", 1)
    if system == "PYPI":
        url = f"https://pypistats.org/packages/{re.sub(r'[-_.]+', '-', name).lower()}"
    else:
        url = f"https://npm-stat.com/charts.html?package={quote(name, safe='@/')}"
    return f"[{count}]({url})"


def dependents(top: str | None, count: str) -> str:
    """A count of dependents that links to the package on deps.dev, which lists them for each version."""
    if not top or not count or count == "0":
        return count
    system, name = top.split(":", 1)
    return f"[{count}](https://deps.dev/{system.lower()}/{quote(name, safe='')})"


def date(day: str | None) -> str:
    """A date in a table, kept on one line: '2026-10-28' would otherwise wrap at its hyphens."""
    return f"[{day}]{{.date}}" if day else ""


def summary_sentence(subject: str, counts: dict) -> str:
    """'github.com/jupyter has 60 public repositories: 23 publish a package, 6 are security ...'

    Each count links to those repos in the page's own tables, which tables.js filters by the query's `has`.
    """

    def fact(count: int, column: str | None, one: str, many: str) -> str:
        return f"{count_link(count, repos_href('', has=column))} {one if count == 1 else many}"

    facts = [
        fact(counts[key], column, one, many)
        for key, column, one, many in (
            ("packaged", "package", "publishes a package", "publish a package"),
            ("boundaries", "security boundary", "is a security boundary", "are security boundaries"),
            ("services", "live service", "deploys a live service", "deploy a live service"),
        )
        if counts[key]
    ]
    sentence = f"{subject} has " + fact(counts["repos"], None, "public repository", "public repositories")
    if facts:
        sentence += ": " + (", ".join(facts[:-1]) + " and " + facts[-1] if len(facts) > 1 else facts[0])
    return sentence + "."


def ref_kind(ref: str) -> str:
    if re.fullmatch(r"[0-9a-f]{40}", ref):
        return "commit"
    return "tag" if re.match(r"v?\d", ref) else "branch"


def write_csv(path: Path, header: list[str], rows: list[list]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


@dataclass
class Table:
    """A table of the site. `rows` are its values, which the CSV download has; `cells` are the Markdown the page shows."""

    header: list[str]
    rows: list[list]
    cells: list[list]

    def __len__(self):
        return len(self.rows)

    def without_org(self) -> Table:
        """The table without its organization column, which is the same on every row of an organization's page."""
        at = self.header.index("organization")

        def drop(row):
            return row[:at] + row[at + 1 :]

        return Table(drop(self.header), [drop(row) for row in self.rows], [drop(row) for row in self.cells])

    def write(self, stem: str):
        """Writes <stem>.csv, which a page includes, and downloads/<stem>.csv."""
        write_csv(GENERATED / f"{stem}.csv", self.header, self.cells)
        write_csv(GENERATED / "downloads" / f"{stem}.csv", self.header, self.rows)


class Data:
    """Everything in output/, with the few facts the pages derive from it."""

    def __init__(self):
        dataset = load("jupyter_repos.json")
        self.repos = {repo["full_name"]: repo for repo in dataset["repos"]}
        self.archived = dataset.get("archived_repos", [])
        self.conda_month = dataset.get("conda_forge_month")  # the month of the conda-forge downloads
        # not before step 8 has written them
        self.coverage, self.attestations = (
            load(name) if (OUTPUT / name).exists() else {}
            for name in ("security_policy_history.json", "attestations_history.json")
        )
        self.scan = load("scan.json")
        self.images = load("images.json")["images"]
        self.orgs = load("repos.json")["orgs"]
        topics = load("topics.json")
        self.topics = topics["topics"]
        self.results = {topic["id"]: {} for topic in self.topics}  # topic -> repo -> answer
        for row in topics["results"]:
            self.results[row["topic"]][row["repo"]] = row
        self.history = load("topics_history.json")  # day -> topic -> status -> number of repos
        with open(OUTPUT / "repos.csv", encoding="utf-8") as file:
            self.table = list(csv.DictReader(file))
        self.jupyter = {org.lower() for org in self.orgs}

    def users(self, name: str) -> set:
        """The other repos that run this repo's actions or build tools without pinning them."""
        used_by = self.repos[name]["used_by"]
        return set(used_by["ci"] + used_by["build"])

    def by_reach(self, names) -> list[str]:
        """Most downloaded first, then most used in other repos' CI."""
        return sorted(
            names, key=lambda name: (-self.repos[name]["max_downloads_last_month"], -len(self.users(name)), name)
        )

    def tokens(self, name: str) -> list[str]:
        return sorted(s for s in self.repos[name]["content"]["workflows"]["secrets"] if REGISTRY_TOKEN.search(s))

    def actions(self, name: str) -> list[tuple[str, str]]:
        """The actions a repo uses, as (action, ref)."""
        return [tuple(use.split("@", 1)) for use in self.scan[name]["uses"]]

    def third_party(self, action: str) -> bool:
        """Not from Jupyter, and not from GitHub itself."""
        return action.split("/")[0].lower() not in self.jupyter | {"actions", "github"}

    def out_of_the_way(self, name: str) -> bool:
        """Documentation and examples that publish nothing and guard nothing: listed after the software."""
        return (
            self.label(name, "kind") in OUT_OF_THE_WAY
            and not self.repos[name]["top_package"]
            and not self.label(name, "security_boundary")
        )

    def cell(self, name: str) -> str:
        """A repo in a table: a link to its page, tagged with its kind so the row gets that color."""
        return f"[{link(name)}]{{.kind-{self.label(name, 'kind')}}}"

    def label(self, name: str, key: str):
        return self.repos[name]["classification"][key]

    def downloads(self, name: str) -> str:
        """Monthly downloads, or nothing for repos that publish no package."""
        repo = self.repos[name]
        return stats(repo["top_package"], n(repo["max_downloads_last_month"])) if repo["top_package"] else ""


def repo_table(data: Data, names) -> Table:
    """The rows of output/repos.csv for these repos, most reached first."""
    by_repo = {row["repo"]: row for row in data.table}
    csv_rows = [by_repo[name] for name in data.by_reach(names)]
    return Table(
        list(data.table[0]), [list(row.values()) for row in csv_rows], [repo_cells(data, row) for row in csv_rows]
    )


def repo_cells(data: Data, row: dict) -> list:
    """A row of output/repos.csv with links and readable package names."""
    return [
        data.cell(row["repo"]),
        row["kind"],
        owner_link(row["owner"]),
        package(row["package"]),
        stats(row["package"], grouped(row["downloads/month"])),
        dependents(row["package"], grouped(row["dependents"])),
        image_cell(row["image"]),
        grouped(row["all-time pulls"]),
        f"[{grouped(row['used in CI'])}](/{slug(row['repo'])}.md#details)" if row["used in CI"] else "",
        plain(row["live service"]),
        f"[{plain(row['security boundary'])}]{{.reason}}" if row["security boundary"] else "",
    ]


def docs_table(data: Data, names) -> Table:
    """Documentation and examples: the ones that deploy a site first."""
    names = sorted(names, key=lambda name: (not data.label(name, "deploys_live_service"), name))
    rows = [[name, data.label(name, "kind"), data.label(name, "deploys_live_service")] for name in names]
    cells = [[data.cell(name), kind, plain(service)] for name, kind, service in rows]
    return Table(["repo", "kind", "live service"], rows, cells)


def published(data: Data, system: str) -> list[tuple[str, dict]]:
    """The packages of one registry as (repo, package), most downloaded first, then most depended on."""
    found = [(name, p) for name, repo in data.repos.items() for p in repo["packages"] if p["system"] == system]
    return sorted(
        found,
        key=lambda item: (-(item[1]["downloads_last_month"] or 0), -(item[1]["dependents"] or 0), item[1]["name"]),
    )


def package_table(data: Data, system: str, names) -> Table:
    """The packages of one registry that these repos publish. PyPI packages also show their conda-forge downloads."""
    found = [(name, p) for name, p in published(data, system) if name in names]
    pypi = system == "PYPI"
    rows = [
        [p["name"], data.repos[name]["org"], name, p["downloads_last_month"], p["dependents"], p["last_published"]]
        + ([p.get("conda_forge_downloads"), p.get("requires_python"), p.get("repo_requires_python")] if pypi else [])
        for name, p in found
    ]
    conda = f"conda-forge downloads in {data.conda_month}" if data.conda_month else "conda-forge downloads"
    header = PACKAGE_HEADER + ([conda, "Requires-Python on PyPI", "Requires-Python in repo"] if pypi else [])
    cells = [package_cells(system, row, p.get("conda_forge_name")) for row, (_, p) in zip(rows, found)]
    return Table(header, rows, cells)


def package_cells(system: str, row: list, conda_name: str | None = None) -> list:
    """A row of a package table with links to the package, its organization, its repo and its conda-forge page."""
    name, org, repo, downloads, dependents, last_published, *pypi = row
    key = f"{system}:{name}"
    if pypi:
        conda, *requires_python = pypi
        url = f"https://anaconda.org/conda-forge/{quote(conda_name, safe='')}" if conda_name else ""
        pypi = [f"[{n(conda)}]({url})" if url else "", *(plain(value) for value in requires_python)]
    return [
        f"[{plain(name)}]({registry_url(key)})",
        org_link(org),
        link(repo),
        stats(key, n(downloads)),
        n(dependents),
        date(last_published),
        *pypi,
    ]


def package_summary(data: Data) -> Table:
    """The table of the registries, which link to their pages."""
    rows, cells = [], []
    for system, title in REGISTRIES.items():
        found = published(data, system)
        counts = [len(found), len({name for name, _ in found}), len({data.repos[name]["org"] for name, _ in found})]
        top = f"{system}:{found[0][1]['name']}" if found else ""
        downloads = found[0][1]["downloads_last_month"] if found else ""
        rows.append([title, *counts, top, downloads])
        cells.append(
            [f"[{title}](/packages/{title.lower()}.md)", *counts, package(top), stats(top, n(downloads)) if top else ""]
        )
    header = ["registry", "packages", "repositories", "organizations", "most downloaded", "downloads/month"]
    return Table(header, rows, cells)


def image_path(image: dict) -> str:
    return f"{image['namespace']}/{image['name']}"


def image_link(registry: str, path: str) -> str:
    """A link to an image on its registry. `path` is 'namespace/name'."""
    url = f"https://hub.docker.com/r/{path}" if registry == "docker.io" else f"https://quay.io/repository/{path}"
    return f"[{plain(path)}]({url})"


def image_table(images: list[dict]) -> Table:
    """The images, most pulled first. Quay publishes no pull counts, so its images come last."""
    ordered = sorted(images, key=lambda i: (-(i["pulls"] or 0), i["registry"], i["namespace"], i["name"]))
    rows = [
        [image_path(i), i["registry"], i["tag"], i["namespace"], i["repo"], i["pulls"], i["last_published"]]
        for i in ordered
    ]
    return Table(IMAGE_HEADER, rows, [image_cells(row) for row in rows])


def image_cells(row: list) -> list:
    """A row of the image table with links to the image, its organization (the registry namespace) and its repo."""
    path, registry, tag, org, repo, pulls, last_published = row
    return [
        image_link(registry, path),
        registry,
        plain(tag),
        org_link(org),
        link(repo) if repo else "",
        n(pulls) if pulls is not None else "",
        date(last_published),
    ]


def status_chip(status: str) -> str:
    return f"[{plain(status)}]{{.status .status-{status.replace('/', '')}}}"


def file_link(data: Data, name: str, path: str) -> str:
    """A link to a file of a repo, at the commit that was scanned."""
    commit = data.repos[name]["content"]["commit"]
    return f"[{plain(path)}](https://github.com/{name}/blob/{commit}/{quote(path, safe='/')})"


def topic_counts(data: Data, topic: dict, names) -> Counter:
    results = data.results[topic["id"]]
    return Counter(results[name]["status"] for name in names)


def in_scope(counts: Counter) -> int:
    return counts["done"] + counts["partial"] + counts["missing"]


COUNTS_HEADER = ["in scope", "done", "partial", "missing", "not applicable"]


def count_values(counts: Counter) -> list[int]:
    return [in_scope(counts), *(counts[status] for status in STATUSES)]


def count_cells(counts: Counter, page: str, **scope) -> list[str]:
    """The counts of count_values(), each linked to the repos it counts in the repository table of a topic page.

    Not the n/a count: that table leaves those repos out.
    """
    statuses = [None, "done", "partial", "missing"]
    linked = [
        count_link(counts[status] if status else in_scope(counts), repos_href(page, **scope, status=status))
        for status in statuses
    ]
    return [*linked, str(counts[NOT_APPLICABLE])]


def progress(counts: Counter) -> int:
    """The percentage of done repos among those the topic applies to. Rounded down, so 100 means finished.

    A topic that applies to none of the repos has nothing left to do, so it is finished too.
    """
    total = in_scope(counts)
    return counts["done"] * 100 // total if total else 100


def progress_cell(counts: Counter) -> str:
    """A bar of the done and partial repos, then the percentage done, or a check mark for a finished topic.

    Raw HTML, since MyST drops a style attribute. The percentage stays in the text, which DataTables sorts by.
    """
    percent = progress(counts)
    total = in_scope(counts)
    partial = counts["partial"] * 100 / total if total else 0
    title = f"{counts['done']} done, {counts['partial']} partial, {counts['missing']} missing"
    classes = "topic-label topic-finished" if percent == 100 else "topic-label"
    label = f'<span class="{classes}">{percent}%</span>'
    return (
        f'<span class="topic-progress" style="--done: {percent}%; --partial: {partial:.1f}%" title="{title}">'
        f'<span class="topic-bar"></span>{label}</span>'
    )


def repos_href(page: str, **filters) -> str:
    """A link to the repository table of a topic page, filtered by tables.js to what the query picks."""
    query = urlencode({key: value for key, value in filters.items() if value}, quote_via=quote)
    return f"{page}{'?' if query else ''}{query}#repositories"


def count_link(count: int, href: str) -> str:
    """A count that links to the repos it counts. Raw HTML, since a Sphinx link has no query."""
    return f'<a href="{html.escape(href)}">{count}</a>' if count else str(count)


def topic_summary(data: Data, names, scope: dict | None = None) -> Table:
    """One row per topic: how far along it is, and how many of these repos have each status.

    Each count links to those repos on the topic page. `scope`, like {"owner": "Jupyter Book"}, is what picks the
    repos of an owner or organization page, which is one folder down; the topic then links there too.
    """
    scope = scope or {}
    root = "../" if scope else ""
    header = ["topic", "progress", "question", *COUNTS_HEADER]
    rows, cells = [], []
    for topic in data.topics:
        counts = topic_counts(data, topic, names)
        rows.append([topic["title"], progress(counts), topic["question"], *count_values(counts)])
        page = f"{root}topics/{topic['id']}.html"
        if scope:
            title = f'<a href="{html.escape(repos_href(page, **scope))}">{html.escape(topic["title"])}</a>'
        else:
            title = f"[{plain(topic['title'])}](/topics/{topic['id']}.md)"
        cells.append([title, progress_cell(counts), plain(topic["question"]), *count_cells(counts, page, **scope)])
    return Table(header, rows, cells)


def topic_group_table(data: Data, topic: dict, column: str) -> Table:
    """The repos by organization or by owner. The most left to do first.

    A group whose repos are all n/a is finished, like a topic that applies to none of the repos.
    """
    if column == "organization":
        group, linked, param = (lambda repo: repo["org"]), org_link, "org"
    else:
        group, linked, param = (lambda repo: owner_of(repo) or NO_OWNER), owner_link, "owner"
    groups = {}
    for name in data.results[topic["id"]]:
        groups.setdefault(group(data.repos[name]), []).append(name)
    rows, cells = [], {}
    for key, names in groups.items():
        counts = topic_counts(data, topic, names)
        rows.append([key, progress(counts), *count_values(counts)])
        # tables.js filters the repository table on the text of its column, which `key` is.
        cells[key] = [linked(key), progress_cell(counts), *count_cells(counts, "", **{param: key})]
    rows.sort(key=lambda row: (-(row[4] + row[5]), row[0]))
    header = [column, "progress", *COUNTS_HEADER]
    if column == "organization" and topic.get("org_link"):
        title, url = topic["org_link"]
        header.append(title)
        for row in rows:
            row.append(url.format(org=row[0]))
            cells[row[0]].append(f"[{plain(title)}]({row[-1]})")
    return Table(header, rows, [cells[row[0]] for row in rows])


def topic_repo_table(data: Data, topic: dict) -> Table:
    """The repos a topic applies to, most reached first."""
    results = data.results[topic["id"]]
    names = data.by_reach(name for name, answer in results.items() if answer["status"] != NOT_APPLICABLE)
    header = ["repository", "owner", "organization", "status", "via", "downloads/month", "reason", "files"]
    rows, cells = [], []
    for name in names:
        answer, repo = results[name], data.repos[name]
        via = ", ".join(answer["via"])
        downloads = repo["max_downloads_last_month"] if repo["top_package"] else ""
        evidence = "; ".join(answer["evidence"])
        rows.append(
            [name, repo["owner"] or "", repo["org"], answer["status"], via, downloads, answer["reason"], evidence]
        )
        files = ", ".join(file_link(data, name, path) for path in answer["evidence"])
        cells.append(
            [
                data.cell(name),
                owner_link(repo["owner"]),
                org_link(repo["org"]),
                status_chip(answer["status"]),
                plain(via),
                data.downloads(name),
                plain(answer["reason"]),
                files,
            ]
        )
    return Table(header, rows, cells)


def topic_history_table(data: Data, topic: dict) -> Table:
    """The days the numbers of a topic changed, newest first."""
    rows, last = [], None
    for day, topics in sorted(data.history.items()):
        counts = topics.get(topic["id"])  # a topic added later has nothing for the earlier days
        if counts and counts != last:
            rows.append([day, *count_values(Counter(counts))])
            last = counts
    rows.reverse()
    header = ["date", *COUNTS_HEADER]
    return Table(header, rows, [[date(row[0]), *row[1:]] for row in rows])


def topic_page(data: Data, topic: dict) -> str:
    stem = f"topic-{topic['id']}"
    tables = {
        "owners": topic_group_table(data, topic, "owner"),
        "orgs": topic_group_table(data, topic, "organization"),
        "repos": topic_repo_table(data, topic),
        "history": topic_history_table(data, topic),
    }
    for part, table in tables.items():
        table.write(f"{stem}-{part}")

    # The topic's counts as a plain Markdown table: one row needs no sorting or search.
    counts = topic_counts(data, topic, data.results[topic["id"]])
    header = ["progress", *COUNTS_HEADER]
    # The page's own name, so that the link without a status drops the status the URL may already have.
    cells = [progress_cell(counts), *count_cells(counts, f"{topic['id']}.html")]
    status = "\n".join(f"| {' | '.join(row)} |" for row in [header, ["---"] * len(header), cells])

    def table(part: str, **filters) -> str:
        return csv_table(f"{stem}-{part}", **filters) if len(tables[part]) else NO_ROWS

    return TOPIC_PAGE.format(
        title=plain(topic["title"]),
        question=plain(topic["question"]),
        status=status,
        # detection and status meanings are inlined so they can use markdown
        detection=topic["detection"],
        legend="\n".join(f"- {status_chip(status)} {topic['meanings'][status]}" for status in STATUSES),
        owners=table("owners"),
        orgs=table("orgs"),
        legend_of_kinds=LEGEND,
        repos=table("repos", by_org=True, by_owner=True, by_status=True, download=True),
        history=table("history"),
    )


def pypi_packages(repo: dict) -> list[dict]:
    return [
        {
            "name": p["name"],
            "published": p["latest_published"],
            "downloads": p["downloads_last_month"],
            "archived": p.get("archived", False),
            "attested": p.get("attested"),
            "conda_downloads": p.get("conda_forge_downloads"),
            "oldest_python": p.get("oldest_python"),
            "repo_oldest_python": p.get("repo_oldest_python"),
        }
        for p in repo["packages"]
        if p["system"] == "PYPI"
    ]


def organizations(data: Data) -> list[dict]:
    """Which orgs have a SECURITY.md in their .github repo, and which of their repos have one of their own."""

    def policy(name):
        return (data.scan.get(name, {}).get("security_policy") or {}).get("path")

    found = []
    for org in data.orgs:
        names = [name for name, repo in data.repos.items() if repo["org"] == org]
        if names:
            github = f"{org}/.github"
            own = [{"repo": name, "path": policy(name)} for name in names if name != github and policy(name)]
            entry = {"name": org, "repos": len(names), "dot_github": github in names, "security_policy": policy(github)}
            found.append(entry | {"own": own})
    return found


def pypi_publishing(workflows: dict) -> str | None:
    """How a repo's workflows seem to publish to PyPI, which says what it takes to get attestations."""
    if any("PYPI" in secret or "TWINE" in secret for secret in map(str.upper, workflows.get("secrets", []))):
        return "token"
    publishes = workflows.get("publishes", [])
    return "workflow" if "pypi" in publishes else "releaser" if "jupyter_releaser" in publishes else None


def npm_packages(repo: dict) -> list[dict]:
    return [
        {
            "name": p["name"],
            "published": p.get("latest_published"),
            "downloads": p.get("downloads_last_month") or 0,
            # data from before step 3 recorded it: trusted publishing from a public repo adds provenance
            "attested": p.get("attested", p.get("trusted_publishing")),
            "trusted_publishing": p.get("trusted_publishing"),
            "deprecated": p.get("deprecated", False),
        }
        for p in repo["packages"]
        if p["system"] == "NPM"
    ]


def topic_json(data: Data, topic: dict) -> dict:
    """The repos a topic applies to, and apart from them those it doesn't, for jupyter.org, which has its own wording
    for done, partial and neither.

    Pages there depend on these names, so only add to them.
    """
    results = data.results[topic["id"]]
    history = topic_history_table(data, topic)
    repos, not_applicable = [], []
    for name in data.by_reach(results):
        repo, answer = data.repos[name], results[name]
        (not_applicable if answer["status"] == NOT_APPLICABLE else repos).append(
            {
                "repo": name,
                "owner": repo["owner"],
                "downloads": repo["max_downloads_last_month"] if repo["top_package"] else None,
                "commit": repo["content"]["commit"],
                "done": answer["status"] == "done",
                "partial": answer["status"] == "partial",
                **{key: answer[key] for key in ["via", "reason", "evidence"]},
                "tested_python": repo["content"]["workflows"].get("tested_python"),
                "last_commit": repo["content"].get("last_commit"),
                "ci": repo.get("ci"),
                "pypi_publishing": pypi_publishing(repo["content"]["workflows"]),
                "packages": pypi_packages(repo),
                "npm_packages": npm_packages(repo),
            }
        )
    return {
        "updated": max(data.history),
        "repos": repos,
        "not_applicable": not_applicable,
        "archived_repos": [
            {
                "repo": repo["full_name"],
                "owner": repo["owner"],
                "packages": pypi_packages(repo),
                "npm_packages": npm_packages(repo),
            }
            for repo in data.archived
        ],
        "history": [dict(zip(history.header, row)) for row in history.rows],
        "organizations": organizations(data),
        "conda_month": data.conda_month,
        "coverage": [{"date": day, **counted} for day, counted in data.coverage.items()],
        "attestations": [{"date": day, **counted} for day, counted in data.attestations.items()],
    }


def topic_pages(data: Data):
    shutil.rmtree(DOCS / "topics", ignore_errors=True)
    (DOCS / "topics").mkdir()
    (GENERATED / "extra" / "topics").mkdir(parents=True)
    for topic in data.topics:
        (DOCS / "topics" / f"{topic['id']}.md").write_text(topic_page(data, topic), encoding="utf-8")
        text = json.dumps(topic_json(data, topic), ensure_ascii=False)
        (GENERATED / "extra" / "topics" / f"{topic['id']}.json").write_text(text, encoding="utf-8")
    pages = "\n".join(f"topics/{topic['id']}" for topic in data.topics)
    (GENERATED / "topics-toctree.md").write_text(f"```{{toctree}}\n:hidden:\n\n{pages}\n```\n", encoding="utf-8")


def repo_topics(data: Data, name: str) -> str:
    lines = []
    for topic in data.topics:
        answer = data.results[topic["id"]][name]
        via = f" via {plain(', '.join(answer['via']))}" if answer["via"] else ""
        files = ", ".join(file_link(data, name, path) for path in answer["evidence"])
        lines.append(
            f"- **[{plain(topic['title'])}](/topics/{topic['id']}.md):** {plain(answer['status'])}{via}."
            f" {plain(answer['reason'])}" + (f" Files: {files}" if files else "")
        )
    return "\n".join(lines)


def csv_table(
    stem: str, by_org: bool = False, by_owner: bool = False, by_status: bool = False, download: bool = False
) -> str:
    """The Markdown for a sortable table whose rows are in <stem>.csv.

    `by_org`, `by_owner`, `by_status`: the table's organization, owner or status column gets a filter. `download`: a
    link to download the rows comes first. Only the repository tables have one: the others are short summaries.
    """
    filters = {"filter-by-org": by_org, "filter-by-owner": by_owner, "filter-by-status": by_status}
    classes = " ".join(["sphinx-datatable", *(cls for cls, on in filters.items() if on)])
    link = f"{{download}}`Download Full CSV </_generated/downloads/{stem}.csv>`\n\n" if download else ""
    return f"{link}```{{csv-table}}\n:file: /_generated/{stem}.csv\n:header-rows: 1\n:class: {classes}\n```"


def sections(
    scope: str,
    topics: Table,
    software: Table,
    docs: Table,
    packages: dict,
    images: Table,
    by_org: bool,
    by_owner: bool = False,
) -> str:
    """The sections of a page: security topics, repositories, packages (a table per registry) and images.

    `packages` maps a registry's title to its table. A table with no rows is left out, and so is a section with no
    table. With more than one section, a line of links to them comes first. `by_org`: the package and image tables
    have an organization column. `by_owner`: the repository tables get an owner filter.
    """
    groups = [  # (title, note, the options of its tables, [(subtitle, table stem, table)])
        ("Security topics", TOPICS_NOTE, {}, [(None, f"{scope}-topics", topics)]),
        (
            "Repositories",
            LEGEND,
            {"by_owner": by_owner, "download": True},
            [("Software", f"{scope}-repos", software), ("Documentation and examples", f"{scope}-docs", docs)],
        ),
        (
            "Packages",
            DOWNLOADS_NOTE,
            {"by_org": by_org},
            [(title, f"{scope}-{title.lower()}", table) for title, table in packages.items()],
        ),
        ("Images", IMAGES_NOTE, {"by_org": by_org}, [(None, f"{scope}-images", images)]),
    ]
    links, parts = [], []
    for title, note, filters, tables in groups:
        tables = [(subtitle, stem, table) for subtitle, stem, table in tables if len(table)]
        if tables:
            links.append(f"[{title} ({sum(len(table) for _, _, table in tables)})](#{title.lower().replace(' ', '-')})")
            blocks = [
                f"### {subtitle}\n\n{csv_table(stem, **filters)}" if subtitle else csv_table(stem, **filters)
                for subtitle, stem, _ in tables
            ]
            parts.append(f"## {title}\n\n{note}\n\n" + "\n\n".join(blocks))
    return "\n\n".join(([" · ".join(links)] if len(links) > 1 else []) + parts)


def write_tables(
    data: Data,
    scope: str,
    names: list[str],
    images: list[dict],
    by_org: bool,
    by_owner: bool = True,
    topic_scope: dict | None = None,
) -> str:
    """Writes the tables of a page that lists repositories, their packages and images. Returns its sections.

    `names` are the repositories of the page. Without `by_org`, the tables of packages and images
    leave out the organization column, which is the same on every row of an organization's page.
    `by_owner`: the repository tables get an owner filter, which an owner's page has no use for.
    `topic_scope`: see topic_summary().
    """
    topics = topic_summary(data, names, topic_scope)
    software = repo_table(data, [name for name in names if not data.out_of_the_way(name)])
    docs = docs_table(data, [name for name in names if data.out_of_the_way(name)])
    packages = {title: package_table(data, system, names) for system, title in REGISTRIES.items()}
    images = image_table(images)
    if not by_org:
        packages = {title: table.without_org() for title, table in packages.items()}
        images = images.without_org()

    topics.write(f"{scope}-topics")
    software.write(f"{scope}-repos")
    docs.write(f"{scope}-docs")
    for title, table in packages.items():
        table.write(f"{scope}-{title.lower()}")
    images.write(f"{scope}-images")
    return sections(scope, topics, software, docs, packages, images, by_org, by_owner)


def image_item(image: dict) -> str:
    """An image on its repo's page: where to find it, how often it was pulled and when it was last published."""
    pulls = f", {n(image['pulls'])} pulls" if image["pulls"] is not None else ""
    path = image_path(image)
    return (
        f"{image_link(image['registry'], path)} on {image['registry']}{pulls}, last published {image['last_published']}"
    )


def repo_page(data: Data, name: str) -> str:
    repo, used_by = data.repos[name], data.repos[name]["used_by"]
    users = [
        f"{len(used_by[key])} {what}"
        for key, what in (("ci", "in their CI"), ("build", "in their builds"), ("ci_pinned", "pinned to a commit"))
        if used_by[key]
    ]

    actions = data.actions(name)
    kinds = Counter(ref_kind(ref) for _, ref in actions)
    risky = [
        f"{plain(action)}\\@{plain(ref)}"
        for action, ref in actions
        if data.third_party(action) and ref_kind(ref) != "commit"
    ]
    summary = ", ".join(f"{kinds[kind]} by {kind}" for kind in ("commit", "tag", "branch") if kinds[kind])
    if set(kinds) == {"commit"}:
        summary = "all pinned to a commit"
    if risky:
        summary += ". Third-party, not pinned: " + ", ".join(risky)

    details = []
    for key, what in (
        ("ci", "Run it in their CI"),
        ("build", "Run it in their builds"),
        ("ci_pinned", "Run it pinned to a commit"),
    ):
        if used_by[key]:
            details.append(f"- **{what}:** {links(used_by[key])}")
    if actions:
        uses = [
            f"{link(action) if action in data.repos else plain(action)}\\@{plain(ref[:7] if ref_kind(ref) == 'commit' else ref)}"
            for action, ref in actions
        ]
        details.append("- **All actions it uses:** " + ", ".join(uses))
    file_types = Counter(repo["content"]["file_types"]).most_common()
    details.append(
        f"- **Files:** {n(repo['content']['n_files'])}: "
        + ", ".join(f"{n(count)} {kind}" for kind, count in file_types)
    )

    workflows = repo["content"]["workflows"]
    return REPO_PAGE.format(
        title=plain(name),
        name=name,
        description=plain(repo["description"]),
        kind=data.label(name, "kind"),
        commit=repo["content"]["commit"][:7],
        sha=repo["content"]["commit"],
        fork=" · fork" if repo["is_fork"] else "",
        owner=f"owned by {owner_link(owner_of(repo))}" if owner_of(repo) else NO_OWNER,
        packages="; ".join(
            f"{package(p['system'] + ':' + p['name'])}, {stats(p['system'] + ':' + p['name'], n(p['downloads_last_month']))} downloads/month,"
            f" {n(p['dependents'])} dependents, last published {p['last_published'] or 'unknown'}"
            for p in repo["packages"]
        )
        or "none",
        images="".join(f"\n  - {image_item(image)}" for image in repo["images"]) or " none",
        users=", ".join(users) or "none",
        service=plain(data.label(name, "deploys_live_service")) or "none",
        boundary=f"yes, it {plain(data.label(name, 'security_boundary'))}"
        if data.label(name, "security_boundary")
        else "no",
        rationale=plain(data.label(name, "rationale")),
        model=plain(data.label(name, "model")),
        topics=repo_topics(data, name),
        workflows=f"{workflows['count']}, run on " + ", ".join(map(plain, workflows["triggers"]))
        if workflows["count"]
        else "none",
        publishes=", ".join(map(plain, workflows["publishes"])) or "nothing",
        secrets=", ".join(map(plain, workflows["secrets"])) or "none",
        actions=f"{len(actions)}, {summary}" if actions else "none",
        build=", ".join(map(plain, data.scan[name]["build_requires"])) or "none",
        details="\n".join(details),
    )


def tally(data: Data, names) -> dict:
    """What the summary sentence and the table of organizations count among these repos."""
    return {
        "repos": len(names),
        "packaged": sum(bool(data.repos[name]["top_package"]) for name in names),
        "boundaries": sum(bool(data.label(name, "security_boundary")) for name in names),
        "services": sum(bool(data.label(name, "deploys_live_service")) for name in names),
        "tokens": sum(bool(data.tokens(name)) for name in names),
    }


def org_pages(data: Data) -> Table:
    """A page per organization, with a page per repository under it. Returns the table of organizations."""
    shutil.rmtree(DOCS / "orgs", ignore_errors=True)  # generated: pages of repos that are gone must go too
    rows, cells = {}, {}  # organization -> its row in the table of organizations, as values and as the page shows it
    top_downloads = {}  # organization -> downloads of its most installed package, to sort by
    for org in data.orgs:
        names = data.by_reach(name for name in data.repos if data.repos[name]["org"] == org)
        org_images = [image for image in data.images if image["namespace"] == org]
        if not names:  # no public, non-archived repositories
            rows[org] = [org, 0, 0, len(org_images), 0, 0, 0, "", ""]
            cells[org] = [plain(org), *rows[org][1:]]
            continue
        body = write_tables(data, org, names, org_images, by_org=False, topic_scope={"org": org})
        (DOCS / "orgs" / org).mkdir(parents=True)
        for name in names:
            (DOCS / f"{slug(name)}.md").write_text(repo_page(data, name), encoding="utf-8")
        counts = tally(data, names)
        pages = "\n".join(slug(name).removeprefix("orgs/") for name in names)
        page = ORG_PAGE.format(
            title=plain(org),
            summary=summary_sentence(f"[github.com/{org}](https://github.com/{org})", counts),
            pages=pages,
            body=body,
        )
        (DOCS / "orgs" / f"{org}.md").write_text(page, encoding="utf-8")
        top = data.repos[names[0]]
        top_downloads[org] = top["max_downloads_last_month"]
        rows[org] = [
            org,
            counts["repos"],
            counts["packaged"],
            len(org_images),
            counts["boundaries"],
            counts["services"],
            counts["tokens"],
            top["top_package"],
            top["max_downloads_last_month"] if top["top_package"] else "",
        ]
        page = f"orgs/{org}.html"
        cells[org] = [
            org_link(org),
            count_link(counts["repos"], repos_href(page)),
            count_link(counts["packaged"], repos_href(page, has="package")),
            count_link(len(org_images), f"{page}#images"),
            count_link(counts["boundaries"], repos_href(page, has="security boundary")),
            count_link(counts["services"], repos_href(page, has="live service")),
            counts["tokens"],  # the repository tables have no column of tokens to filter by
            package(top["top_package"]),
            data.downloads(names[0]),
        ]
    # By their most installed package, then by size. The sidebar lists them in the same order.
    order = sorted(rows, key=lambda org: (-top_downloads.get(org, 0), -rows[org][1]))
    pages = "\n".join(f"orgs/{org}" for org in order if rows[org][1])
    (GENERATED / "orgs-toctree.md").write_text(f"```{{toctree}}\n:hidden:\n\n{pages}\n```\n", encoding="utf-8")
    header = [
        "organization",
        "repos",
        "publish a package",
        "container images",
        "security boundaries",
        "live services",
        "long-lived tokens",
        "most installed package",
        "downloads/month",
    ]
    return Table(header, [rows[org] for org in order], [cells[org] for org in order])


def owner_pages(data: Data) -> Table:
    """A page per owner, with the sections of an organization page for the repos it owns. Returns the table of owners."""
    shutil.rmtree(DOCS / "owners", ignore_errors=True)
    (DOCS / "owners").mkdir()
    owners = Counter(owner_of(repo) for repo in data.repos.values())
    owners.pop(None, None)
    order = [owner for owner, _ in owners.most_common()]
    rows, cells = [], []
    for owner in order:
        names = data.by_reach(name for name, repo in data.repos.items() if owner_of(repo) == owner)
        images = [image for image in data.images if image["repo"] in names]
        body = write_tables(
            data,
            f"owner-{owner_slug(owner)}",
            names,
            images,
            by_org=True,
            by_owner=False,
            topic_scope={"owner": owner},
        )
        counts = tally(data, names)
        page = OWNER_PAGE.format(title=plain(owner), summary=summary_sentence(plain(owner), counts), body=body)
        (DOCS / "owners" / f"{owner_slug(owner)}.md").write_text(page, encoding="utf-8")
        orgs = sorted({data.repos[name]["org"] for name in names})
        rows.append(
            [owner, counts["repos"], ", ".join(orgs), counts["packaged"], counts["boundaries"], counts["services"]]
        )
        page = f"owners/{owner_slug(owner)}.html"
        cells.append(
            [
                owner_link(owner),
                count_link(counts["repos"], repos_href(page)),
                ", ".join(map(org_link, orgs)),
                count_link(counts["packaged"], repos_href(page, has="package")),
                count_link(counts["boundaries"], repos_href(page, has="security boundary")),
                count_link(counts["services"], repos_href(page, has="live service")),
            ]
        )
    pages = "\n".join(f"owners/{owner_slug(owner)}" for owner in order)
    (GENERATED / "owners-toctree.md").write_text(f"```{{toctree}}\n:hidden:\n\n{pages}\n```\n", encoding="utf-8")
    header = ["owner", "repos", "organizations", "publish a package", "security boundaries", "live services"]
    return Table(header, rows, cells)


def build() -> dict:
    shutil.rmtree(GENERATED, ignore_errors=True)
    GENERATED.mkdir()
    data = Data()
    names = list(data.repos)

    # Organizations, with a page per organization and repository
    org_pages(data).write("orgs")
    owner_pages(data).write("owners")
    topic_pages(data)

    # All organizations: the home page, whose package and image tables the pages of packages and images show too
    body = write_tables(data, "all", names, data.images, by_org=True)
    (GENERATED / "home.md").write_text(
        summary_sentence("Project Jupyter", tally(data, names)) + "\n\n" + body, encoding="utf-8"
    )

    # Published packages: a summary of the registries
    package_summary(data).write("packages")

    return {"downloads_note": DOWNLOADS_NOTE, "images_note": IMAGES_NOTE}
