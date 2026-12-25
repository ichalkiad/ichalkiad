import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import make_cards as mc


def repo(**overrides):
    base = {
        "name": "demo",
        "nameWithOwner": "me/demo",
        "url": "https://github.com/me/demo",
        "description": "A short description.",
        "isFork": False,
        "parent": None,
        "stargazerCount": 3,
        "forkCount": 0,
        "primaryLanguage": {"name": "Python", "color": "#3572A5"},
    }
    return base | overrides


def test_read_list_keeps_order_and_resolves_owner(tmp_path):
    path = tmp_path / "pinned.yml"
    path.write_text("# comment\n- b\n\n- other/a  # trailing comment\n")
    assert mc.read_list(path, "me") == [("me", "b"), ("other", "a")]


def test_write_list_round_trips_and_marks_cutoff(tmp_path):
    path = tmp_path / "pinned.yml"
    repos = [("me", f"r{i}") for i in range(10)] + [("other", "x")]
    mc.write_list(path, repos, "me")
    lines = path.read_text().splitlines()
    assert lines.index(mc.CUTOFF) == lines.index("- r9") - 1
    assert "- other/x" in lines
    assert mc.read_list(path, "me") == repos


def test_merge_keeps_order_drops_non_public_appends_new():
    listed = [("me", "B"), ("other", "x"), ("me", "gone"), ("me", "a"), ("me", "b")]
    public = ["new", "a", "b", "me"]
    assert mc.merge(listed, public, "me") == [
        ("me", "B"),
        ("other", "x"),
        ("me", "a"),
        ("me", "new"),
    ]


def test_merge_from_empty_list_uses_public_order():
    assert mc.merge([], ["c", "a"], "me") == [("me", "c"), ("me", "a")]


def test_public_repos_follows_pages(monkeypatch):
    pages = iter(
        [
            {
                "nodes": [{"name": "a"}],
                "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
            },
            {
                "nodes": [{"name": "b"}],
                "pageInfo": {"hasNextPage": False, "endCursor": None},
            },
        ]
    )
    queries = []

    def fake(query, token):
        queries.append(query)
        return {"data": {"repositoryOwner": {"repositories": next(pages)}}}

    monkeypatch.setattr(mc, "graphql", fake)
    assert mc.public_repos("me", "t") == ["a", "b"]
    assert 'after: "c1"' in queries[1] and "after" not in queries[0]


def test_public_repos_unknown_owner(monkeypatch):
    monkeypatch.setattr(mc, "graphql", lambda q, t: {"data": {"repositoryOwner": None}})
    with pytest.raises(RuntimeError, match="nobody"):
        mc.public_repos("nobody", "t")


def test_read_list_needs_an_owner(tmp_path):
    path = tmp_path / "pinned.yml"
    path.write_text("- demo\n")
    with pytest.raises(ValueError, match="no owner"):
        mc.read_list(path, None)


def test_parse_reports_missing_repositories():
    body = {"data": {"r0": repo(), "r1": None}, "errors": [{"message": "not found"}]}
    with pytest.raises(RuntimeError, match="me/gone"):
        mc.parse(body, [("me", "demo"), ("me", "gone")])


def test_wrap_truncates_with_ellipsis():
    lines = mc.wrap("word " * 40, 20, 2)
    assert len(lines) == 2
    assert lines[-1].endswith("…") and len(lines[-1]) <= 20
    assert mc.wrap("fits", 20, 2) == ["fits"]
    assert mc.wrap("", 20, 2) == []


def test_clip():
    assert mc.clip("short", 10) == "short"
    assert mc.clip("a" * 12, 10) == "a" * 9 + "…"


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"description": None, "primaryLanguage": None},
        {"description": 'Tags <b> & "quotes" ' * 10, "forkCount": 2},
        {"isFork": True, "parent": {"nameWithOwner": "upstream/" + "x" * 60}},
    ],
)
def test_render_is_valid_svg_within_bounds(fields):
    root = ET.fromstring(mc.render(repo(**fields)))
    texts = root.findall("{http://www.w3.org/2000/svg}text")
    assert texts[0].text == "demo"
    for t in texts:
        assert 0 < float(t.get("y")) <= mc.HEIGHT - mc.PAD
        assert len(t.text) <= mc.DESC_CHARS + 2


def test_grid_and_replace_block():
    block = mc.grid([repo(), repo(name="two", nameWithOwner="me/two")])
    assert 'src="cards/me_two.svg"' in block
    readme = f"Intro\n{mc.START}\nold\n{mc.END}\nOutro\n"
    assert mc.replace_block(readme, block) == f"Intro\n{block}\nOutro\n"
    assert mc.replace_block("Intro\n", block) == f"Intro\n\n{block}\n"
