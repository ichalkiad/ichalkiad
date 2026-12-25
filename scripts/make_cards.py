"""Keep pinned.yml in step with the owner's public repositories and render its top 9 as cards.

pinned.yml keeps the order the owner gives it. Public repositories not yet listed
are added at the bottom; the owner's repositories that are no longer public are
removed; entries of other owners stay. The first nine entries each become
``cards/<owner>_<name>.svg``, and the README section between the card markers is
rewritten as a grid of linked cards, three per row, in list order.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import textwrap
import urllib.request
from pathlib import Path
from xml.sax.saxutils import escape

log = logging.getLogger(__name__)

MAX_REPOS = 9
START, END = "<!-- cards:start -->", "<!-- cards:end -->"
CUTOFF = "# --- entries below this line are not shown ---"
LIST_HEADER = """\
# Repositories for the profile grid: the first 9 are shown, left to right, top to bottom.
# Move lines to change the grid. Public repositories you create are added at the bottom,
# and ones you delete or make private are removed. Add others' repositories as owner/repo.
# This file is rewritten by scripts/make_cards.py, so comments other than these are dropped.
"""

WIDTH, HEIGHT = 280, 150
PAD = 16
# Characters per 12px line that fit in WIDTH - 2 * PAD, with margin for capitals.
DESC_CHARS = 38
LINE_HEIGHT = 17

QUERY_FIELDS = """
  name nameWithOwner url description isFork stargazerCount forkCount
  parent { nameWithOwner }
  primaryLanguage { name color }
"""


def read_list(path: Path, default_owner: str | None) -> list[tuple[str, str]]:
    """Return ``(owner, name)`` pairs from a list file of ``- repo`` or ``- owner/repo`` lines."""
    repos = []
    for line in path.read_text().splitlines():
        entry = line.split("#", 1)[0].strip().removeprefix("-").strip()
        if not entry:
            continue
        owner, _, name = entry.rpartition("/")
        owner = owner or default_owner
        if not owner:
            raise ValueError(
                f"{entry!r} has no owner: write it as owner/repo or pass --owner"
            )
        repos.append((owner, name))
    return repos


def write_list(path: Path, repos: list[tuple[str, str]], owner: str) -> None:
    """Write ``repos`` as a list file, with a comment marking where the grid ends."""
    lines = [f"- {n}" if o == owner else f"- {o}/{n}" for o, n in repos]
    if len(lines) > MAX_REPOS:
        lines.insert(MAX_REPOS, CUTOFF)
    path.write_text(LIST_HEADER + "\n".join(lines) + "\n")


def merge(
    listed: list[tuple[str, str]], public: list[str], owner: str
) -> list[tuple[str, str]]:
    """Return ``listed`` without the owner's non-public repositories, then new public ones.

    Names compare case-insensitively, as on GitHub. The profile repository itself
    (named like its owner) is never added.
    """
    available = {n.lower() for n in public}
    kept, seen = [], set()
    for o, n in listed:
        key = (o.lower(), n.lower())
        if key in seen:
            continue
        if o.lower() == owner.lower() and n.lower() not in available:
            log.warning("Dropping %s/%s: not a public repository of %s", o, n, owner)
            continue
        seen.add(key)
        kept.append((o, n))
    new = [
        (owner, n)
        for n in public
        if (owner.lower(), n.lower()) not in seen and n.lower() != owner.lower()
    ]
    return kept + new


def build_query(repos: list[tuple[str, str]]) -> str:
    """Return one GraphQL query that reads every repository, aliased ``r0``, ``r1``, ..."""
    parts = [
        f"r{i}: repository(owner: {json.dumps(o)}, name: {json.dumps(n)}) {{{QUERY_FIELDS}}}"
        for i, (o, n) in enumerate(repos)
    ]
    return "{" + "\n".join(parts) + "}"


def graphql(query: str, token: str) -> dict:
    """Send ``query`` to the GitHub GraphQL API and return the decoded response."""
    request = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query}).encode(),
        headers={
            "Authorization": f"bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def public_repos(owner: str, token: str) -> list[str]:
    """Return the names of ``owner``'s public repositories, forks included, last pushed first."""
    names, after = [], None
    while True:
        cursor = f", after: {json.dumps(after)}" if after else ""
        body = graphql(
            f"{{ repositoryOwner(login: {json.dumps(owner)}) {{ repositories(first: 100, "
            "privacy: PUBLIC, ownerAffiliations: OWNER, "
            f"orderBy: {{field: PUSHED_AT, direction: DESC}}{cursor}) "
            "{ nodes { name } pageInfo { hasNextPage endCursor } } } }",
            token,
        )
        owner_data = (body.get("data") or {}).get("repositoryOwner")
        if not owner_data:
            raise RuntimeError(
                f"Cannot list repositories of {owner}: {body.get('errors')}"
            )
        page = owner_data["repositories"]
        names += [node["name"] for node in page["nodes"]]
        if not page["pageInfo"]["hasNextPage"]:
            return names
        after = page["pageInfo"]["endCursor"]


def fetch(repos: list[tuple[str, str]], token: str) -> list[dict]:
    """Fetch card fields for every repository in one GraphQL request."""
    return parse(graphql(build_query(repos), token), repos)


def parse(body: dict, repos: list[tuple[str, str]]) -> list[dict]:
    """Return the repositories of a GraphQL response in list order; fail if any is missing."""
    data = body.get("data") or {}
    missing = [f"{o}/{n}" for i, (o, n) in enumerate(repos) if not data.get(f"r{i}")]
    if missing:
        raise RuntimeError(f"Cannot read {', '.join(missing)}: {body.get('errors')}")
    return [data[f"r{i}"] for i in range(len(repos))]


def clip(text: str, width: int) -> str:
    """Return ``text`` cut to ``width`` characters, ending with an ellipsis if it was cut."""
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


def wrap(text: str, width: int, max_lines: int) -> list[str]:
    """Wrap ``text`` to ``width`` characters, ending with an ellipsis past ``max_lines``."""
    lines = textwrap.wrap(text, width)
    if len(lines) <= max_lines:
        return lines
    last = lines[max_lines - 1]
    return lines[: max_lines - 1] + [last[: width - 1].rstrip() + "…"]


def render(repo: dict) -> str:
    """Return the SVG card for one repository."""
    y = PAD + 14
    body = [
        f'<text class="name" x="{PAD}" y="{y}">{escape(clip(repo["name"], 30))}</text>'
    ]
    if repo["isFork"] and repo["parent"]:
        y += 17
        forked = clip("Forked from " + repo["parent"]["nameWithOwner"], DESC_CHARS + 2)
        body.append(f'<text class="muted" x="{PAD}" y="{y}">{escape(forked)}</text>')
    y += 6  # gap between header and description
    footer_y = HEIGHT - PAD
    max_lines = (footer_y - 20 - y) // LINE_HEIGHT
    for line in wrap(repo["description"] or "", DESC_CHARS, max_lines):
        y += LINE_HEIGHT
        body.append(f'<text class="desc" x="{PAD}" y="{y}">{escape(line)}</text>')

    x = PAD
    footer = []
    language = repo["primaryLanguage"]
    if language:
        color = escape(language["color"] or "#8b949e", {'"': "&quot;"})
        footer.append(
            f'<circle cx="{x + 6}" cy="{footer_y - 4}" r="6" fill="{color}"/>'
        )
        footer.append(
            f'<text class="muted" x="{x + 17}" y="{footer_y}">{escape(language["name"])}</text>'
        )
        x += 17 + 7 * len(language["name"]) + 16
    footer.append(
        f'<text class="muted" x="{x}" y="{footer_y}">★ {repo["stargazerCount"]}</text>'
    )
    if repo["forkCount"]:
        x += 7 * (2 + len(str(repo["stargazerCount"]))) + 16
        footer.append(
            f'<text class="muted" x="{x}" y="{footer_y}">⑂ {repo["forkCount"]}</text>'
        )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">
<title>{escape(repo["nameWithOwner"])}</title>
<style>
  text {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans", Helvetica, Arial, sans-serif; }}
  .card {{ fill: #ffffff; stroke: #d0d7de; }}
  .name {{ fill: #0969da; font-size: 14px; font-weight: 600; }}
  .desc {{ fill: #59636e; font-size: 12px; }}
  .muted {{ fill: #59636e; font-size: 12px; }}
  @media (prefers-color-scheme: dark) {{
    .card {{ fill: #0d1117; stroke: #3d444d; }}
    .name {{ fill: #4493f8; }}
    .desc, .muted {{ fill: #9198a1; }}
  }}
</style>
<rect class="card" x="0.5" y="0.5" width="{WIDTH - 1}" height="{HEIGHT - 1}" rx="6"/>
{chr(10).join(body + footer)}
</svg>
"""


def card_path(repo: dict) -> str:
    return "cards/" + repo["nameWithOwner"].replace("/", "_") + ".svg"


def grid(repos: list[dict]) -> str:
    """Return the README block of linked cards; at 32% width three fit on a row."""
    images = [
        f'<a href="{escape(r["url"])}"><img src="{card_path(r)}" alt="{escape(r["name"])}" width="32%"></a>'
        for r in repos
    ]
    return "\n".join([START, '<p align="center">', *images, "</p>", END])


def replace_block(readme: str, block: str) -> str:
    """Replace the marked card section of ``readme``, or append one if it has none."""
    start, end = readme.find(START), readme.find(END)
    if start == -1 or end < start:
        return readme.rstrip() + "\n\n" + block + "\n"
    return readme[:start] + block + readme[end + len(END) :]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[1]
    )
    parser.add_argument("--owner", default=os.environ.get("GITHUB_REPOSITORY_OWNER"))
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        raise SystemExit("Set GITHUB_TOKEN or GH_TOKEN to read repository data")
    if not args.owner:
        raise SystemExit("Pass --owner or set GITHUB_REPOSITORY_OWNER")

    path = args.root / "pinned.yml"
    listed = read_list(path, args.owner) if path.exists() else []
    merged = merge(listed, public_repos(args.owner, token), args.owner)
    write_list(path, merged, args.owner)
    repos = fetch(merged[:MAX_REPOS], token)

    cards = args.root / "cards"
    cards.mkdir(exist_ok=True)
    wanted = {card_path(r) for r in repos}
    for old in cards.glob("*.svg"):
        if f"cards/{old.name}" not in wanted:
            old.unlink()
    for repo in repos:
        (args.root / card_path(repo)).write_text(render(repo))

    readme = args.root / "README.md"
    text = readme.read_text() if readme.exists() else ""
    readme.write_text(replace_block(text, grid(repos)))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    main()
