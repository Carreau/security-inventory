"""Step 3: which PyPI/npm packages each repo publishes, with downloads and dependents.

Candidates: the packages a repo's manifests declare, plus a package named like the repo.
The PyPI/npm entry must confirm a candidate (see `reason`). Forks are skipped. If several
repos qualify, the one the registry links to wins, then the one declaring it in the
shallowest folder (deeper copies are usually stubs or vendored).

Downloads: pypistats.org (last 30 days) and api.npmjs.org (last month). conda-forge downloads of the PyPI packages: the
latest month of Anaconda's public download counts (see conda_forge_downloads).
Dependents and last published date: deps.dev (see deps_dev).
How the latest release was published, and the Python versions it allows: PyPI and npm (see publishing).

Usage: python scripts/3_packages.py [--all-downloads]    Output: output/packages.json
--all-downloads fetches every download count, instead of reusing most of the last run's.
"""

import argparse
import re
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import PurePosixPath

import pyarrow.compute as pc
import pyarrow.parquet as pq
from common import (
    OUTPUT,
    Progress,
    fetch_file,
    fetch_json,
    github_repos_in,
    load_json,
    pep503,
    quote,
    retries,
    save_json,
)


def registry_entry(system: str, name: str) -> dict | None:
    """What PyPI or npm says about a package: its exact name, the GitHub repos it links to, and its
    authors and maintainers. None if the package does not exist."""
    if system == "PYPI":
        body = fetch_json(f"https://pypi.org/pypi/{quote(name)}/json")
        if body is None:
            return None
        info = body["info"]
        urls = [info.get("home_page"), info.get("download_url"), *(info.get("project_urls") or {}).values()]
        people = [info.get(key) or "" for key in ("author", "author_email", "maintainer", "maintainer_email")]
        name = info["name"]
    else:
        # With no wait, 8 threads on kept-open connections got npm to refuse us for minutes (HTTP 429). 0.1 s gives
        # about the rate of the runs that opened a connection per request, which npm accepted.
        body = fetch_json(f"https://registry.npmjs.org/{quote(name)}/latest", delay=0.1)
        if not isinstance(body, dict) or "version" not in body:
            return None
        repository = body.get("repository")
        urls = [repository.get("url") if isinstance(repository, dict) else repository, body.get("homepage")]
        people = [str(body.get("author") or "")] + [str(m) for m in body.get("maintainers") or []]
        name = body.get("name", name)
    links = set()
    for url in urls:
        if isinstance(url, str):
            links |= github_repos_in(url)
    return {"name": name, "links": sorted(links), "people": " ".join(people)}


def reason(repo: dict, system: str, entry: dict, declared: bool, jupyter_orgs: set) -> str | None:
    """Why the registry confirms that `repo` publishes this package, or None.

    `declared` is True when one of the repo's manifests declares the package, False when the
    package is only a guess from the repo's name.
    """
    links = entry["links"]
    package = pep503(entry["name"].split("/")[-1] if system == "NPM" else entry["name"])  # "@scope/name" -> "name"
    repo_name = pep503(repo["name"])
    names_match = package.startswith(repo_name) or package.endswith(repo_name) or repo_name.startswith(package)
    links_here = repo["full_name"].lower() in links
    links_same_name = any(link.split("/")[1] == repo["name"].lower() for link in links)
    jupyter_owned = (
        any(link.split("/")[0] in jupyter_orgs for link in links)
        or re.search(r"jupyter|ipython", entry["people"], re.I) is not None
    )

    if links_here and (declared or names_match):
        return "registry links to this repo"
    if declared and links_same_name:
        return "declared here; registry links to a same-named repo (this repo's former home)"
    if declared and jupyter_owned:
        return "declared here; registry entry is Jupyter-owned"
    if declared and names_match and not links:
        return "declared here under the repo's own name; registry has no conflicting link"
    return None


# api.npmjs.org allows about 40 requests a minute: it refused the 41st in a row, and 0.68 a second got through. Its
# refusals say "Retry-After: 0", so we keep under the limit instead.
NPM_DOWNLOADS_DELAY = 1.5


def downloads(system: str, name: str) -> int | None:
    if system == "PYPI":
        # pypistats.org allows 60 requests per window (its X-RateLimit headers); past that, fetch_json waits for the reset.
        body = fetch_json(f"https://pypistats.org/api/packages/{quote(pep503(name))}/recent", delay=1.1)
        return body["data"]["last_month"] if body else None
    body = fetch_json(f"https://api.npmjs.org/downloads/point/last-month/{quote(name)}", delay=NPM_DOWNLOADS_DELAY)
    return body["downloads"] if body else None


def reused_downloads(previous: dict, day: int) -> dict:
    """The download counts of the last run to keep, by (system, name). They are monthly totals and the slowest thing to
    fetch, as both sites limit how often we ask, so each day only a seventh of them is fetched again."""
    return {
        (p["system"], p["name"]): p["downloads_last_month"]
        for p in previous.get("accepted", []) + previous.get("archived_repos", [])
        if p["downloads_last_month"] is not None and zlib.crc32(p["name"].encode()) % 7 != day % 7
    }


def npm_bulk_downloads(names: list[str]) -> dict[str, int | None]:
    """Last month's downloads of unscoped npm packages, up to 128 per request. npm takes no scoped names in bulk."""
    counts = {}
    for start in range(0, len(names), 128):
        batch = names[start : start + 128]
        url = "https://api.npmjs.org/downloads/point/last-month/" + ",".join(quote(name) for name in batch)
        body = fetch_json(url, delay=NPM_DOWNLOADS_DELAY) or {}
        if len(batch) == 1:  # for one name, npm answers with that package's counts, not a mapping
            body = {batch[0]: body}
        counts |= {name: (body.get(name) or {}).get("downloads") for name in batch}  # null: no such package
    return counts


# conda-forge splits these PyPI packages in two: the one with the PyPI name depends on this one, so every install gets
# it, and most come through other packages. Only its downloads count for the PyPI package.
CONDA_FORGE_PARTS = {"nbconvert-core": "nbconvert", "jupyterhub-base": "jupyterhub"}


def conda_forge_downloads(today: date) -> tuple[str | None, dict]:
    """conda-forge downloads in the latest month of Anaconda's public dataset, the files condastats reads.

    Returns the month and {normalized name: (conda name, downloads)}. Names are normalized like PyPI's, so that
    jupyter_core on conda-forge matches jupyter-core on PyPI; when several conda names match, their downloads add up
    and the most downloaded names the package. The packages of CONDA_FORGE_PARTS count instead of their PyPI names.
    Anaconda publishes a month in the first weeks of the next.
    """
    month = today.replace(day=1)
    for _ in range(3):
        month = (month - timedelta(days=1)).replace(day=1)
        path = fetch_file(f"https://anaconda-package-data.s3.amazonaws.com/conda/monthly/{month:%Y/%Y-%m}.parquet")
        if path:
            break
    else:
        return None, {}
    table = pq.read_table(path, columns=["data_source", "pkg_name", "counts"])
    table = table.filter(pc.equal(table["data_source"], "conda-forge"))
    totals = table.group_by("pkg_name").aggregate([("counts", "sum")]).sort_by([("counts_sum", "descending")])
    found = {}
    for row in totals.to_pylist():
        if pep503(row["pkg_name"]) in CONDA_FORGE_PARTS.values():
            continue  # counted through its part, which every install gets too
        key = CONDA_FORGE_PARTS.get(pep503(row["pkg_name"]), pep503(row["pkg_name"]))
        name, total = found.get(key, (row["pkg_name"], 0))
        found[key] = (name, total + row["counts_sum"])
    return f"{month:%Y-%m}", found


def deps_dev(system: str, name: str) -> dict:
    """What deps.dev knows about a package: how many packages depend on it, when it was last published, and when its
    default version (the one installed when no version is asked for) was published.

    dependents is the largest count over its default and 12 newest versions. All are None if deps.dev does not
    know the package.
    """
    package = f"systems/{system.lower()}/packages/{quote(pep503(name) if system == 'PYPI' else name)}"
    info = fetch_json(f"https://api.deps.dev/v3/{package}")
    if info is None:
        return {"dependents": None, "last_published": None, "latest_published": None}
    versions = info["versions"]
    newest = sorted(versions, key=lambda v: v.get("publishedAt") or "")[-12:]
    default = [v for v in versions if v.get("isDefault")]
    counts = []
    for version in sorted({v["versionKey"]["version"] for v in newest + default}):
        answer = fetch_json(f"https://api.deps.dev/v3alpha/{package}/versions/{quote(version)}:dependents") or {}
        counts.append(answer.get("dependentCount", 0))
    last_published = max((v.get("publishedAt") or "" for v in versions), default="")[:10]
    latest_published = (default[0].get("publishedAt") or "")[:10] if default else ""
    return {
        "dependents": max(counts, default=0),
        "last_published": last_published or None,
        "latest_published": latest_published or None,
    }


def publishing(system: str, name: str) -> dict:
    """Whether the latest release has attestations (on PyPI on every file, on npm as provenance), for npm whether it
    used trusted publishing and is deprecated, and for PyPI its Requires-Python and whether the project is archived."""
    if system == "PYPI":
        body = fetch_json(f"https://pypi.org/pypi/{quote(name)}/json")
        version, files = body["info"]["version"], [file["filename"] for file in body["urls"]]
        base = f"https://pypi.org/integrity/{quote(name)}/{quote(version)}"
        # Only the simple API says a project is archived.
        simple = fetch_json(
            f"https://pypi.org/simple/{quote(pep503(name))}/?format=application/vnd.pypi.simple.v1+json"
        )
        return {
            "archived": ((simple or {}).get("project-status") or {}).get("status") == "archived",
            "attested": bool(files) and all(fetch_json(f"{base}/{quote(file)}/provenance") for file in files),
            "requires_python": body["info"].get("requires_python") or None,
        }
    body = fetch_json(f"https://registry.npmjs.org/{quote(name)}/latest", delay=0.1)
    return {
        "attested": bool((body.get("dist") or {}).get("attestations")),
        "deprecated": bool(body.get("deprecated")),  # npm's "archived", set version by version
        "trusted_publishing": bool((body.get("_npmUser") or {}).get("trustedPublisher")),
    }


def find_candidates(repos: dict, scan: dict) -> dict:
    """Packages each repo might publish.

    Returns {(system, package name, repo): depth}, where depth is how many folders deep the declaring
    manifest sits (1 = repo root), or None when the candidate is only a guess from the repo's name.
    """
    candidates = {}
    for full_name, repo in repos.items():
        if repo["is_fork"]:
            continue
        for package in scan[full_name]["packages"]:
            if package["in_test_or_example_folder"]:
                continue
            depth = len(PurePosixPath(package["path"]).parts)
            key = (package["system"], package["name"], full_name)
            candidates[key] = min(depth, candidates.get(key) or depth)
        for system in ("PYPI", "NPM"):
            candidates.setdefault((system, repo["name"].lower(), full_name), None)
    return candidates


def pick_publishers(candidates: dict, entries: dict, repos: dict, jupyter_orgs: set) -> tuple[list, list]:
    """Keep the candidates the registry confirms, and one repo per package. Returns (accepted, rejected)."""
    best = {}  # (system, package name) -> (rank, package); the lowest rank wins
    rejected = []
    for (system, name, full_name), depth in sorted(candidates.items()):
        entry = entries[(system, name)]
        if entry is None:
            continue
        why = reason(repos[full_name], system, entry, depth is not None, jupyter_orgs)
        if not why:
            rejected.append({"system": system, "name": entry["name"], "repo": full_name})
            continue
        # The repo the registry links to first, then the shallowest manifest; name guesses come last.
        rank = (full_name.lower() not in entry["links"], depth or 99)
        key = (system, entry["name"])
        if key not in best or rank < best[key][0]:
            best[key] = (rank, {"system": system, "name": entry["name"], "repo": full_name, "reason": why})
    accepted = sorted((package for _, package in best.values()), key=lambda p: (p["repo"], p["system"], p["name"]))
    return accepted, rejected


def archived_repo_packages(full_names: list[str], reused: dict) -> list[dict]:
    """The PyPI and npm packages of archived repos. Those aren't cloned, so a package is found only if it has the repo's
    name and links back to it."""
    found = []
    for full_name in full_names:
        for system in ("PYPI", "NPM"):
            entry = registry_entry(system, full_name.split("/")[1].lower())
            if entry and full_name.lower() in entry["links"]:
                name = entry["name"]
                package = {
                    "system": system,
                    "name": name,
                    "repo": full_name,
                    "downloads_last_month": reused[system, name]
                    if (system, name) in reused
                    else downloads(system, name),
                }
                found.append(package | deps_dev(system, name) | publishing(system, name))
    return found


def took(what: str, since: float) -> float:
    """Print how long a part took, for the run log, and return the time now."""
    now = time.perf_counter()
    print(f"{what}: {now - since:.0f} s; retries so far: {retries()}", flush=True)
    return now


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--all-downloads", action="store_true", help="reuse no download count from the last run")
    args = parser.parse_args()
    start = time.perf_counter()
    inventory = load_json(OUTPUT / "repos.json")
    repos = {repo["full_name"]: repo for repo in inventory["repos"]}
    scan = load_json(OUTPUT / "scan.json")

    candidates = find_candidates(repos, scan)
    names = sorted({(system, name) for system, name, _ in candidates})
    lookup = Progress("registry lookups", len(names)).wrap(lambda key: registry_entry(*key))
    with ThreadPoolExecutor(8) as pool:
        entries = dict(zip(names, pool.map(lookup, names)))
    packages, rejected = pick_publishers(candidates, entries, repos, set(inventory["orgs"]))
    start = took(f"{len(names)} registry lookups", start)

    describe = Progress("deps.dev and publishing", len(packages)).wrap(
        lambda p: deps_dev(p["system"], p["name"]) | publishing(p["system"], p["name"])
    )
    with ThreadPoolExecutor(16) as pool:  # mostly deps.dev, up to 14 requests per package
        known = list(pool.map(describe, packages))
    start = took(f"deps.dev and publishing of {len(packages)} packages", start)

    path = OUTPUT / "packages.json"
    previous = load_json(path) if path.exists() and not args.all_downloads else {}
    reused = reused_downloads(previous, date.today().toordinal())
    counted = Progress("downloads", len(packages))

    def count_downloads(system):
        since = time.perf_counter()
        mine = [package for package in packages if package["system"] == system]
        unscoped = [p["name"] for p in mine if system == "NPM" and not p["name"].startswith("@")]
        known_counts = {name: count for (of, name), count in reused.items() if of == system}
        bulk = known_counts | npm_bulk_downloads([name for name in unscoped if name not in known_counts])
        for package in mine:
            name = package["name"]
            package["downloads_last_month"] = bulk[name] if name in bulk else downloads(system, name)
            counted.tick()
        return time.perf_counter() - since

    # pypistats.org and api.npmjs.org limit how often we may call them: one request at a time to each, both at once.
    with ThreadPoolExecutor(2) as pool:
        pypi, npm = pool.map(count_downloads, ("PYPI", "NPM"))  # unpacking raises any error from the threads
    took(f"downloads (PyPI {pypi:.0f} s, npm {npm:.0f} s)", start)
    for package, deps in zip(packages, known):
        package.update(deps)

    archived = archived_repo_packages([repo["full_name"] for repo in inventory["archived_repos"]], reused)
    month, conda = conda_forge_downloads(date.today())
    for package in packages + archived:
        if package["system"] == "PYPI":
            name, count = conda.get(pep503(package["name"]), (None, None))
            package |= {"conda_forge_name": name, "conda_forge_downloads": count}
    found = {"accepted": packages, "rejected": rejected, "archived_repos": archived, "conda_forge_month": month}
    save_json(OUTPUT / "packages.json", found)
    n_repos = len({p["repo"] for p in packages})
    print(f"{len(packages)} packages from {n_repos} repos; {len(rejected)} candidates rejected")


if __name__ == "__main__":
    main()
