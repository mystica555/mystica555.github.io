#!/usr/bin/env python3
"""Regenerate the repository cards in index.html from the public GitHub API."""

from __future__ import annotations

import json
import os
import re
from html import escape
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

USER = "mystica555"
AUTHOR_NAMES = frozenset({"mike hodson", USER.lower()})
SITE_REPO = f"{USER}.github.io"
PINNED = ("TVPowerSync",)
PINNED_CONTRIBUTIONS = ("leo-editor/leo-editor",)
FEATURED_EXTRAS = {"TVPowerSync": ("KDE Plasma 6",)}
API = "https://api.github.com"
INDEX = Path(__file__).resolve().parent.parent / "index.html"
INDENT = "          "

LANG_COLORS = {
    "C": "#555555",
    "C++": "#f34b7d",
    "CSS": "#563d7c",
    "Go": "#00add8",
    "HTML": "#e34c26",
    "Java": "#b07219",
    "JavaScript": "#f1e05a",
    "Objective-C": "#438eff",
    "PHP": "#4f5d95",
    "Python": "#3572a5",
    "Ruby": "#701516",
    "Rust": "#dea584",
    "Shell": "#89e051",
    "TypeScript": "#3178c6",
}
DEFAULT_LANG_COLOR = "#8b949e"

_PARENT_CACHE: dict[str, dict] = {}
_REPO_CACHE: dict[str, dict] = {}


def api_get(path: str):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"{USER}-homepage-updater",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    request = Request(f"{API}{path}", headers=headers)
    try:
        with urlopen(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise SystemExit(f"GitHub API request failed ({exc.code}) for {path}: {detail}") from exc
    except URLError as exc:
        raise SystemExit(f"GitHub API request failed for {path}: {exc.reason}") from exc


def fetch_repos() -> list[dict]:
    repos: list[dict] = []
    page = 1
    while True:
        batch = api_get(f"/users/{USER}/repos?per_page=100&type=owner&page={page}")
        if not isinstance(batch, list):
            raise SystemExit(f"Unexpected API response for page {page}")
        repos.extend(batch)
        if len(batch) < 100:
            return repos
        page += 1


def fetch_repo(full_name: str) -> dict:
    key = full_name.lower()
    if key in _REPO_CACHE:
        return _REPO_CACHE[key]

    repo = api_get(f"/repos/{quote(full_name, safe='/')}")
    if not isinstance(repo, dict):
        raise SystemExit(f"Unexpected API response for repo {full_name}")

    _REPO_CACHE[key] = repo
    return repo


def fetch_contributed_prs() -> dict[str, dict]:
    """Return PR summary stats keyed by lowercase upstream full_name."""
    query = quote(f"author:{USER} type:pr is:public", safe="")
    contributions: dict[str, dict] = {}
    page = 1
    while page <= 10:
        payload = api_get(
            f"/search/issues?q={query}&sort=updated&order=desc&per_page=100&page={page}"
        )
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            raise SystemExit(f"Unexpected search API response for page {page}")

        for item in items:
            repo_url = item.get("repository_url") or ""
            prefix = f"{API}/repos/"
            if not repo_url.startswith(prefix):
                continue
            full_name = repo_url[len(prefix):]
            if full_name.lower().startswith(f"{USER.lower()}/"):
                continue

            key = full_name.lower()
            entry = contributions.setdefault(
                key,
                {
                    "full_name": full_name,
                    "total": 0,
                    "open": 0,
                    "merged": 0,
                    "latest": "",
                },
            )
            entry["total"] += 1
            if item.get("state") == "open":
                entry["open"] += 1
            if (item.get("pull_request") or {}).get("merged_at"):
                entry["merged"] += 1
            activity = item.get("updated_at") or item.get("created_at") or ""
            if activity > entry["latest"]:
                entry["latest"] = activity

        if len(items) < 100:
            break
        page += 1

    return contributions


def commit_is_by_user(commit: dict) -> bool:
    for role in ("author", "committer"):
        login = ((commit.get(role) or {}).get("login") or "").lower()
        if login == USER.lower():
            return True
    raw = commit.get("commit") or {}
    for role in ("author", "committer"):
        name = ((raw.get(role) or {}).get("name") or "").strip().lower()
        if name in AUTHOR_NAMES:
            return True
    return False


def fork_user_branches(repo: dict, parent: dict) -> list[str]:
    """Return branch names on a fork whose tip commit was authored by USER."""
    if not parent.get("full_name"):
        return []
    pushed_at = repo.get("pushed_at") or ""
    created_at = repo.get("created_at") or ""
    if not pushed_at or pushed_at <= created_at:
        return []

    fork_full = repo["full_name"]
    parent_full = parent["full_name"]
    fork_branches = api_get(f"/repos/{quote(fork_full, safe='/')}/branches?per_page=100")
    parent_branches = api_get(f"/repos/{quote(parent_full, safe='/')}/branches?per_page=100")
    if not isinstance(fork_branches, list) or not isinstance(parent_branches, list):
        return []

    parent_shas = {b["name"]: b["commit"]["sha"] for b in parent_branches}
    default_branch = repo.get("default_branch") or ""

    candidates: list[tuple[str, str]] = []
    for branch in fork_branches:
        name = branch["name"]
        sha = branch["commit"]["sha"]
        if name not in parent_shas:
            candidates.append((name, sha))
        elif name == default_branch and parent_shas.get(name) != sha:
            candidates.append((name, sha))

    changed: list[str] = []
    for name, sha in candidates[:25]:
        commit = api_get(f"/repos/{quote(fork_full, safe='/')}/commits/{quote(sha, safe='')}")
        if isinstance(commit, dict) and commit_is_by_user(commit):
            changed.append(name)

    return changed


def fork_parent(repo: dict) -> dict:
    """Return the upstream repo object, fetching it if the list response omitted it."""
    full_name = repo["full_name"]
    if full_name in _PARENT_CACHE:
        return _PARENT_CACHE[full_name]

    parent = repo.get("parent") or {}
    if not parent.get("full_name"):
        detail = api_get(f"/repos/{quote(full_name, safe='/')}")
        parent = detail.get("parent") or {}

    if parent.get("full_name"):
        _REPO_CACHE.setdefault(parent["full_name"].lower(), parent)

    _PARENT_CACHE[full_name] = parent
    return parent


def description(repo: dict) -> str:
    text = " ".join((repo.get("description") or "").split())
    if text:
        return escape(text)

    if repo.get("fork"):
        parent = fork_parent(repo)
        if parent.get("full_name"):
            return f"Fork of {escape(parent['full_name'])}."

    return "No description provided."


def page_url(repo: dict) -> str | None:
    if not repo.get("has_pages"):
        return None

    homepage = (repo.get("homepage") or "").strip()
    if homepage.startswith(("http://", "https://")):
        return homepage

    return f"https://{USER}.github.io/{quote(repo['name'])}/"


def lang_color(language: str) -> str:
    return LANG_COLORS.get(language, DEFAULT_LANG_COLOR)


def meta_item(repo: dict) -> str | None:
    language = repo.get("language")
    if not language:
        return None
    return (
        f'<li><span class="lang-dot" style="--dot: {lang_color(language)}" '
        f'aria-hidden="true"></span>{escape(language)}</li>'
    )


def action_links(repo: dict) -> list[str]:
    code_url = escape(repo["html_url"], quote=True)
    live_url = page_url(repo)
    links: list[str] = []

    if live_url:
        links.append(
            f'<a class="btn btn-primary" href="{escape(live_url, quote=True)}">'
            f'Visit the page <span aria-hidden="true">&#8599;</span></a>'
        )

    links.append(
        f'<a class="btn" href="{code_url}">'
        f'Source code <span aria-hidden="true">&#8599;</span></a>'
    )
    return links


def render_project(repo: dict, featured: bool) -> str:
    card_class = "card card-featured" if featured else "card"
    lines = [
        f'<article class="{card_class}">',
        '  <div class="card-head">',
        f'    <h3><a href="{escape(repo["html_url"], quote=True)}">{escape(repo["name"])}</a></h3>',
        '  </div>',
        f'  <p class="desc">{description(repo)}</p>',
    ]

    meta = [item for item in (meta_item(repo),) if item]
    if featured:
        meta.extend(f'<li>{escape(extra)}</li>' for extra in FEATURED_EXTRAS.get(repo["name"], ()))
    if meta:
        lines.append('  <ul class="meta">')
        lines.extend(f'    {item}' for item in meta)
        lines.append('  </ul>')

    lines.append('  <div class="actions">')
    lines.extend(f'    {link}' for link in action_links(repo))
    lines.append('  </div>')
    lines.append('</article>')
    return "\n".join(lines)


def pr_summary(stats: dict | None) -> str | None:
    if not stats or not stats.get("total"):
        return None

    merged = stats.get("merged", 0)
    open_count = stats.get("open", 0)
    total = stats["total"]

    if merged and open_count:
        return f"{merged} merged, {open_count} open PRs"
    if merged:
        return f"{merged} merged {'PR' if merged == 1 else 'PRs'}"
    if open_count:
        return f"{open_count} open {'PR' if open_count == 1 else 'PRs'}"
    return f"{total} {'PR' if total == 1 else 'PRs'}"


def render_contribution(
    repo: dict,
    stats: dict | None,
    fork_repo: dict | None,
    changed_branches: list[str],
    featured: bool,
) -> str:
    card_class = "card card-featured" if featured else "card"
    lines = [
        f'<article class="{card_class}">',
        '  <div class="card-head">',
        f'    <h3><a href="{escape(repo["html_url"], quote=True)}">{escape(repo["name"])}</a></h3>',
        '  </div>',
        f'  <p class="desc">{description(repo)}</p>',
    ]

    meta = [item for item in (meta_item(repo),) if item]
    meta.append(f'<li>{escape(repo["full_name"])}</li>')
    summary = pr_summary(stats)
    if summary:
        meta.append(f'<li>{escape(summary)}</li>')
    elif changed_branches:
        branch_label = (
            changed_branches[0]
            if len(changed_branches) == 1
            else f"{len(changed_branches)} branches"
        )
        meta.append(f'<li>{escape(branch_label)}</li>')

    lines.append('  <ul class="meta">')
    lines.extend(f'    {item}' for item in meta)
    lines.append('  </ul>')

    actions: list[str] = []
    if stats and stats.get("total"):
        pr_query = quote(f"is:pr author:{USER}", safe="")
        prs_url = f'{repo["html_url"]}/pulls?q={pr_query}'
        actions.append(
            f'<a class="btn btn-primary" href="{escape(prs_url, quote=True)}">'
            f'My PRs <span aria-hidden="true">&#8599;</span></a>'
        )
        if fork_repo:
            actions.append(
                f'<a class="btn" href="{escape(fork_repo["html_url"], quote=True)}">'
                f'My fork <span aria-hidden="true">&#8599;</span></a>'
            )
        else:
            actions.append(
                f'<a class="btn" href="{escape(repo["html_url"], quote=True)}">'
                f'Upstream <span aria-hidden="true">&#8599;</span></a>'
            )
    elif fork_repo:
        actions.append(
            f'<a class="btn btn-primary" href="{escape(fork_repo["html_url"], quote=True)}">'
            f'My fork <span aria-hidden="true">&#8599;</span></a>'
        )
        actions.append(
            f'<a class="btn" href="{escape(repo["html_url"], quote=True)}">'
            f'Upstream <span aria-hidden="true">&#8599;</span></a>'
        )
    else:
        actions.append(
            f'<a class="btn btn-primary" href="{escape(repo["html_url"], quote=True)}">'
            f'Upstream <span aria-hidden="true">&#8599;</span></a>'
        )

    lines.append('  <div class="actions">')
    lines.extend(f'    {link}' for link in actions)
    lines.append('  </div>')
    lines.append('</article>')
    return "\n".join(lines)


def render_fork(repo: dict) -> str:
    parent = fork_parent(repo)
    lines = [
        '<article class="card">',
        '  <div class="card-head">',
        f'    <h3><a href="{escape(repo["html_url"], quote=True)}">{escape(repo["name"])}</a></h3>',
        '  </div>',
        f'  <p class="desc">{description(repo)}</p>',
        '  <div class="card-foot">',
    ]

    language = repo.get("language") or parent.get("language")
    if language:
        lines.append(
            f'    <span class="lang"><span class="lang-dot" style="--dot: {lang_color(language)}" '
            f'aria-hidden="true"></span>{escape(language)}</span>'
        )

    if parent.get("full_name"):
        parent_url = parent.get("html_url") or f"https://github.com/{parent['full_name']}"
        lines.append(
            f'    <span class="fork-of">Fork of '
            f'<a href="{escape(parent_url, quote=True)}">{escape(parent["full_name"])}</a></span>'
        )

    lines.extend([
        '  </div>',
        '</article>',
    ])
    return "\n".join(lines)


def replace_block(html: str, name: str, body: str) -> str:
    pattern = re.compile(
        rf"(?P<indent>[ \t]*)<!-- {re.escape(name)}:start -->.*?<!-- {re.escape(name)}:end -->",
        re.DOTALL,
    )
    match = pattern.search(html)
    if not match:
        raise SystemExit(f"Missing {name}:start / {name}:end markers in {INDEX}")

    indent = match.group("indent")
    block = f"{indent}<!-- {name}:start -->\n{body}\n{indent}<!-- {name}:end -->"
    return html[:match.start()] + block + html[match.end():]


def indent_cards(cards: list[str]) -> str:
    body = "\n\n".join(cards)
    return "\n".join(f"{INDENT}{line}" if line else "" for line in body.splitlines())


def main() -> None:
    original = INDEX.read_text(encoding="utf-8")
    for marker in ("projects", "contributions", "forks", "repo-count"):
        if f"<!-- {marker}:start -->" not in original:
            raise SystemExit(f"Missing {marker}:start marker in {INDEX}")

    repos = fetch_repos()
    visible = [repo for repo in repos if repo["name"] != SITE_REPO]
    own = [repo for repo in visible if not repo.get("fork")]
    forks = [repo for repo in visible if repo.get("fork")]

    fork_by_parent: dict[str, dict] = {}
    changed_fork_branches: dict[str, list[str]] = {}
    for repo in forks:
        parent = fork_parent(repo)
        if parent.get("full_name"):
            parent_key = parent["full_name"].lower()
            fork_by_parent[parent_key] = repo
            branches = fork_user_branches(repo, parent)
            if branches:
                changed_fork_branches[parent_key] = branches

    by_name = {repo["name"]: repo for repo in own}
    pinned = [by_name[name] for name in PINNED if name in by_name]
    pinned_names = {repo["name"] for repo in pinned}

    remaining = [repo for repo in own if repo["name"] not in pinned_names]
    remaining.sort(key=lambda repo: repo["name"].lower())
    remaining.sort(key=lambda repo: repo.get("pushed_at") or "", reverse=True)

    pr_stats = fetch_contributed_prs()
    pinned_contrib_keys = [name.lower() for name in PINNED_CONTRIBUTIONS]
    pinned_contrib_set = set(pinned_contrib_keys)

    discovered_contrib_keys = set(pr_stats) | set(changed_fork_branches)

    def contrib_full_name(key: str) -> str:
        if key in pr_stats:
            return pr_stats[key]["full_name"]
        if key in fork_by_parent:
            return fork_parent(fork_by_parent[key])["full_name"]
        return next(name for name in PINNED_CONTRIBUTIONS if name.lower() == key)

    def contrib_activity(key: str) -> str:
        pr_latest = (pr_stats.get(key) or {}).get("latest") or ""
        fork_pushed = (fork_by_parent.get(key) or {}).get("pushed_at") or ""
        return max(pr_latest, fork_pushed)

    ordered_contrib_keys = list(pinned_contrib_keys)
    remaining_contribs = [
        key for key in discovered_contrib_keys if key not in pinned_contrib_set
    ]
    remaining_contribs.sort(key=lambda key: contrib_full_name(key).lower())
    remaining_contribs.sort(key=contrib_activity, reverse=True)
    ordered_contrib_keys.extend(remaining_contribs)

    contributed_keys = set(ordered_contrib_keys)
    contribution_cards: list[str] = []
    for key in ordered_contrib_keys:
        upstream = fetch_repo(contrib_full_name(key))
        contribution_cards.append(
            render_contribution(
                upstream,
                stats=pr_stats.get(key),
                fork_repo=fork_by_parent.get(key),
                changed_branches=changed_fork_branches.get(key, []),
                featured=key in pinned_contrib_set,
            )
        )

    project_cards = [
        render_project(repo, featured=repo["name"] in pinned_names)
        for repo in pinned + remaining
    ]
    other_forks = [
        repo
        for repo in forks
        if (fork_parent(repo).get("full_name") or "").lower() not in contributed_keys
    ]
    fork_cards = [
        render_fork(repo)
        for repo in sorted(other_forks, key=lambda repo: repo["name"].lower())
    ]

    updated = replace_block(original, "projects", indent_cards(project_cards))
    updated = replace_block(updated, "contributions", indent_cards(contribution_cards))
    updated = replace_block(updated, "forks", indent_cards(fork_cards))
    updated, count = re.subn(
        r"(<!-- repo-count:start -->).*?(<!-- repo-count:end -->)",
        rf"\g<1>{len(repos)}\g<2>",
        updated,
        flags=re.DOTALL,
    )
    if count != 1:
        raise SystemExit(f"Expected one repo-count marker pair in {INDEX}")

    if updated == original:
        print(f"index.html is already current ({len(repos)} public repositories).")
        return

    INDEX.write_text(updated, encoding="utf-8")
    print(
        f"Updated index.html: {len(project_cards)} projects, "
        f"{len(contribution_cards)} contributed, "
        f"{len(fork_cards)} forks, {len(repos)} public repositories."
    )


if __name__ == "__main__":
    main()
