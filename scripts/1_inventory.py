"""Step 1: list the public repositories of the GitHub organizations in ORGS.

Archived and empty repos are left out: archived ones are read-only, run no CI and cut no releases,
and empty ones have no code, so there is nothing in them to secure.

Usage: python scripts/1_inventory.py    Needs: the GitHub CLI (`gh auth login`).
Output: output/repos.json
"""

import datetime
import json
import subprocess

from common import OUTPUT, Progress, save_json

# The GitHub organizations of Project Jupyter, written by hand.
ORGS = [
    "binder-examples",
    "binderhub-ci-repos",
    "ipython",
    "jupyter",
    "jupyter-book",
    "jupyter-governance",
    "jupyter-incubator",
    "jupyter-resources",
    "jupyter-server",
    "jupyter-standard",
    "jupyter-standards",
    "jupyter-widgets",
    "jupyter-xeus",
    "jupytercon",
    "jupyterhealth",
    "jupyterhub",
    "jupyterlab",
    "jupyterlite",
    "voila-dashboards",
    "voila-gallery",
]


CI_STATUS = """query($org: String!, $endCursor: String) {
  organization(login: $org) {
    repositories(first: 50, after: $endCursor, privacy: PUBLIC, isArchived: false) {
      pageInfo { hasNextPage endCursor }
      nodes { nameWithOwner defaultBranchRef { target { ... on Commit { statusCheckRollup { state } } } } }
    }
  }
}"""


def ci_status(org: str) -> dict[str, str | None]:
    """{repo: the CI status of the last commit on its default branch}: "success", "failure", "error", "pending",
    "expected", or None without CI. Empty if GitHub refuses: not every token can read it, and it's only nice to have."""
    query = (
        ".data.organization.repositories.nodes[]"
        " | [.nameWithOwner, .defaultBranchRef.target.statusCheckRollup.state] | @json"
    )
    command = ["gh", "api", "graphql", "--paginate", "-f", f"query={CI_STATUS}", "-f", f"org={org}", "--jq", query]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        print(f"no CI status for {org}: {result.stderr.strip()}")
        return {}
    return {name: state and state.lower() for name, state in map(json.loads, result.stdout.splitlines())}


def owners(org: str) -> dict[str, str | None]:
    """{repo: its Owner custom property}. The REST listing of an org's repos carries each repo's custom properties,
    so a page of 100 repos costs one request instead of one per repo."""
    query = ".[] | [.full_name, .custom_properties.Owner] | @json"  # a string: always printed on one line
    command = ["gh", "api", "--paginate", f"orgs/{org}/repos?type=public&per_page=100", "--jq", query]
    lines = subprocess.run(command, capture_output=True, text=True, check=True).stdout.splitlines()
    return dict(json.loads(line) for line in lines)


def public_repos(org: str) -> list[dict]:
    command = [
        "gh",
        "repo",
        "list",
        org,
        "--visibility",
        "public",
        "--no-archived",
        "--limit",
        "1000",
        "--json",
        "nameWithOwner,description,isFork,isEmpty",
    ]
    listing = json.loads(subprocess.run(command, capture_output=True, text=True, check=True).stdout)
    owner, ci = owners(org), ci_status(org)
    repos = []
    for item in listing:
        if item["isEmpty"]:
            continue
        full_name = item["nameWithOwner"]
        repos.append(
            {
                "full_name": full_name,
                "org": org,
                "name": full_name.split("/")[1],
                "description": item["description"] or None,
                "is_fork": item["isFork"],
                "owner": owner.get(full_name),
                "ci": ci.get(full_name),
            }
        )
    return repos


def archived_repos(org: str) -> list[dict]:
    """Listed apart: only their PyPI packages are of interest."""
    command = ["gh", "repo", "list", org, "--visibility", "public", "--archived", "--source", "--limit", "1000"]
    command += ["--json", "nameWithOwner"]
    listing = json.loads(subprocess.run(command, capture_output=True, text=True, check=True).stdout)
    owner = owners(org)
    names = sorted(item["nameWithOwner"] for item in listing)
    return [{"full_name": name, "owner": owner.get(name)} for name in names]


def main():
    listed = Progress("orgs listed", len(ORGS)).wrap(public_repos)
    repos = [repo for org in ORGS for repo in listed(org)]
    repos.sort(key=lambda repo: repo["full_name"].lower())
    archived = [repo for org in ORGS for repo in archived_repos(org)]
    inventory = {"fetched_on": str(datetime.date.today()), "orgs": ORGS, "repos": repos, "archived_repos": archived}
    save_json(OUTPUT / "repos.json", inventory)
    print(f"{len(repos)} public, non-archived repos in {len(ORGS)} orgs")


if __name__ == "__main__":
    main()
