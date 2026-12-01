import importlib.util
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "pr-review/scripts/post_review.py"
SPEC = importlib.util.spec_from_file_location("post_review", SCRIPT)
PR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PR)
HEAD = "a" * 40


def review(**overrides):
    base = {
        "head_sha": HEAD,
        "score": 4,
        "verdict": "One nit.",
        "summary": "Adds a thing.\n\n- It works.",
        "files": [{"path": "src/a.rs", "overview": "Parses | splits input"}],
        "comments": [
            {"path": "src/a.rs", "line": 12, "start_line": 10, "severity": "P2",
             "title": "Name hides intent", "body": "Rename it.", "suggestion": "let parsed = x;"},
        ],
    }
    base.update(overrides)
    return base


def test_summary_carries_score_markers_and_footer():
    body = PR.render_summary(review(), "owner/repo", 2, [], "Codex")
    assert body.startswith(PR.SUMMARY_MARKER)
    assert "## Confidence Score: 4/5" in body
    assert "<!-- codex_confidence_score:4 -->" in body
    assert f"<!-- codex_reviewed_sha:{HEAD} -->" in body
    assert "Reviews (2)" in body and "Reviewed by Codex" in body
    assert "Parses \\| splits input" in body
    assert "0 P0 · 0 P1 · 1 P2" in body


def test_markers_round_trip_through_regexes():
    body = PR.render_summary(review(score=3, comments=[]), "owner/repo", 5, [], "Codex")
    assert PR.SCORE_RE.search(body).group(1) == "3"
    assert PR.COUNT_RE.search(body).group(1) == "5"
    assert PR.SHA_RE.search(body).group(1) == HEAD
    assert "No issues found." in body


def test_inline_payload_is_a_comment_review_with_ranges_and_suggestions():
    payload = PR.review_payload(review(), HEAD)
    assert payload["event"] == "COMMENT" and payload["commit_id"] == HEAD
    (c,) = payload["comments"]
    assert c["start_line"] == 10 and c["line"] == 12 and c["side"] == "RIGHT"
    assert "```suggestion\nlet parsed = x;\n```" in c["body"]
    assert c["body"].startswith("🟡 **P2** **Name hides intent**")


def test_unplaced_comments_move_into_summary():
    r = review()
    body = PR.render_summary(r, "owner/repo", 1, r["comments"], "Codex")
    assert "Comments outside the diff" in body and "`src/a.rs:12`" in body


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"score": 6}, "score must be"),
        ({"head_sha": "abc"}, "head_sha"),
        ({"summary": " "}, "summary is required"),
        ({"comments": [{"path": "a", "line": 1, "severity": "P3", "title": "t", "body": "b"}]}, "severity"),
        ({"comments": [{"path": "a", "line": 1, "start_line": 1, "severity": "P2", "title": "t", "body": "b"}]}, "start_line"),
        ({"score": 3, "comments": [{"path": "a", "line": 1, "severity": "P0", "title": "t", "body": "b"}]}, "P0"),
        ({"score": 5, "comments": [{"path": "a", "line": 1, "severity": "P1", "title": "t", "body": "b"}]}, "P1"),
    ],
)
def test_validate_rejects_bad_reviews(overrides, message):
    with pytest.raises(PR.ReviewError, match=message):
        PR.validate(review(**overrides))


def test_post_refuses_when_head_moved(monkeypatch):
    monkeypatch.setattr(PR, "gh", lambda args, payload=None: {"head": {"sha": "b" * 40}})
    with pytest.raises(PR.ReviewError, match="head moved"):
        PR.post("owner/repo", 1, review(), dry_run=True, reviewer="Codex")


def test_post_falls_back_to_single_comments_and_patches_existing_summary(monkeypatch):
    calls = []
    existing = {"id": 7, "html_url": "u", "body": PR.SUMMARY_MARKER + "\n<!-- codex_review_count:2 -->"}
    two = review(comments=[
        {"path": "a", "line": 1, "severity": "P2", "title": "ok", "body": "b"},
        {"path": "b", "line": 9, "severity": "P2", "title": "off diff", "body": "b"},
    ])

    def fake_gh(args, payload=None):
        calls.append((args[0], payload))
        if args[0] == "repos/owner/repo/pulls/1":
            return {"head": {"sha": HEAD}}
        if args[0].endswith("/issues/1/comments"):
            return [[existing]]
        if args[0].endswith("/reviews"):
            if len(payload["comments"]) > 1 or payload["comments"][0]["path"] == "b":
                raise PR.ReviewError("422")
            return {}
        return {}

    monkeypatch.setattr(PR, "gh", fake_gh)
    out = PR.post("owner/repo", 1, two, dry_run=False, reviewer="Codex")
    assert out["inline"] == 1 and out["unplaced"] == 1
    patch = [p for a, p in calls if a == "repos/owner/repo/issues/comments/7"][0]
    assert "Reviews (3)" in patch["body"] and "Comments outside the diff" in patch["body"]
