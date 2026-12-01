#!/usr/bin/env python3
"""Post a Greptile-style review to a GitHub pull request.

The agent writes its findings to a JSON file; this script does the mechanics:
check the review still matches the PR head, render the summary comment, upsert
it (one summary per PR, edited on each rerun), and post the inline comments as a
single COMMENT review. It never approves, requests changes, or merges.

Usage:
  python post_review.py --repo OWNER/NAME --pr 25 --review review.json [--dry-run]
  python post_review.py --repo OWNER/NAME --pr 25 --last-reviewed   # print last reviewed SHA

review.json:
{
  "head_sha": "<40-char SHA the review read>",
  "score": 4,                         # 1-5
  "verdict": "Safe to merge after the P2 nits.",
  "summary": "One paragraph, then bullets (markdown).",
  "files": [{"path": "src/a.rs", "overview": "What changed and why it matters"}],
  "diagram": "flowchart LR\n  A --> B",   # optional mermaid body
  "standards": "markdown",                 # optional, Standards axis
  "spec": "markdown",                      # optional, Spec axis
  "comments": [
    {"path": "src/a.rs", "line": 42, "start_line": 40, "severity": "P1",
     "title": "Short claim", "body": "Why it breaks and what to do.",
     "suggestion": "replacement lines"}      # start_line, suggestion optional
  ]
}
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from typing import Any

SUMMARY_MARKER = "<!-- codex_review_summary -->"
SCORE_RE = re.compile(r"<!-- codex_confidence_score:(\d) -->")
COUNT_RE = re.compile(r"<!-- codex_review_count:(\d+) -->")
SHA_RE = re.compile(r"<!-- codex_reviewed_sha:([0-9a-f]{40}) -->")
SEVERITY_BADGE = {"P0": "🔴 **P0**", "P1": "🟠 **P1**", "P2": "🟡 **P2**"}
VERDICTS = {
    5: "Safe to merge",
    4: "Safe to merge after minor fixes",
    3: "Fix the flagged issues before merging",
    2: "Significant problems; needs rework",
    1: "Do not merge",
}


class ReviewError(Exception):
    pass


# ---------- GitHub mechanics ----------

def gh(args: list[str], payload: dict | None = None) -> Any:
    cmd = ["gh", "api", *args]
    if payload is not None:
        cmd += ["--input", "-"]
    proc = subprocess.run(
        cmd,
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise ReviewError(f"gh api {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return json.loads(proc.stdout) if proc.stdout.strip() else None


def find_summary(repo: str, pr: int) -> dict | None:
    comments = gh([f"repos/{repo}/issues/{pr}/comments", "--paginate", "--slurp"])
    flat = [c for page in comments for c in page] if comments and isinstance(comments[0], list) else comments or []
    for comment in reversed(flat):
        if SUMMARY_MARKER in (comment.get("body") or ""):
            return comment
    return None


# ---------- Validation and rendering (pure) ----------

def validate(review: dict) -> None:
    score = review.get("score")
    if not isinstance(score, int) or not 1 <= score <= 5:
        raise ReviewError("score must be an integer from 1 to 5")
    if not re.fullmatch(r"[0-9a-f]{40}", review.get("head_sha", "")):
        raise ReviewError("head_sha must be the full 40-character commit SHA the review read")
    if not (review.get("summary") or "").strip():
        raise ReviewError("summary is required")
    for i, c in enumerate(review.get("comments", [])):
        for key in ("path", "line", "severity", "title", "body"):
            if key not in c:
                raise ReviewError(f"comments[{i}] is missing {key}")
        if c["severity"] not in SEVERITY_BADGE:
            raise ReviewError(f"comments[{i}].severity must be P0, P1 or P2")
        if "start_line" in c and c["start_line"] >= c["line"]:
            raise ReviewError(f"comments[{i}].start_line must be below line")
    worst = min((c["severity"] for c in review.get("comments", [])), default=None)
    if worst == "P0" and score > 2:
        raise ReviewError("a P0 finding caps the score at 2")
    if worst == "P1" and score > 4:
        raise ReviewError("a P1 finding caps the score at 4")


def render_comment(c: dict) -> str:
    parts = [f"{SEVERITY_BADGE[c['severity']]} **{c['title'].strip()}**", "", c["body"].strip()]
    if c.get("suggestion") is not None:
        parts += ["", "```suggestion", c["suggestion"].rstrip("\n"), "```"]
    return "\n".join(parts)


def render_summary(review: dict, repo: str, review_count: int, unplaced: list[dict], reviewer: str) -> str:
    score = review["score"]
    sha = review["head_sha"]
    comments = review.get("comments", [])
    counts = {s: sum(1 for c in comments if c["severity"] == s) for s in ("P0", "P1", "P2")}
    lines = [
        SUMMARY_MARKER,
        f"## Confidence Score: {score}/5",
        "",
        f"**{VERDICTS[score]}.** {review.get('verdict', '').strip()}".rstrip(),
        "",
        "### Summary",
        "",
        review["summary"].strip(),
    ]
    files = review.get("files") or []
    if files:
        lines += ["", "### Important Files Changed", "", "| File | Overview |", "|---|---|"]
        for f in files:
            overview = f["overview"].replace("|", "\\|").replace("\n", " ")
            lines.append(f"| `{f['path']}` | {overview} |")
    lines += [
        "",
        f"### Findings: {counts['P0']} P0 · {counts['P1']} P1 · {counts['P2']} P2",
    ]
    if not comments:
        lines += ["", "No issues found."]
    else:
        lines.append("")
        for c in sorted(comments, key=lambda c: c["severity"]):
            lines.append(f"- {SEVERITY_BADGE[c['severity']]} `{c['path']}:{c['line']}` {c['title'].strip()}")
    if unplaced:
        lines += ["", "<details><summary>Comments outside the diff</summary>", ""]
        for c in unplaced:
            lines += [f"`{c['path']}:{c['line']}`", "", render_comment(c), ""]
        lines.append("</details>")
    for heading, key in (("Standards", "standards"), ("Spec", "spec")):
        if (review.get(key) or "").strip():
            lines += ["", f"<details><summary><h3>{heading}</h3></summary>", "", review[key].strip(), "", "</details>"]
    if (review.get("diagram") or "").strip():
        lines += [
            "",
            "<details open><summary><h3>Diagram</h3></summary>",
            "",
            "```mermaid",
            "%%{init: {'theme': 'neutral'}}%%",
            review["diagram"].strip(),
            "```",
            "</details>",
        ]
    lines += [
        "",
        f"<!-- codex_confidence_score:{score} -->",
        f"<!-- codex_review_count:{review_count} -->",
        f"<!-- codex_reviewed_sha:{sha} -->",
        "",
        f"<sub>Reviews ({review_count}) · Last reviewed commit: "
        f"[`{sha[:7]}`](https://github.com/{repo}/commit/{sha}) · Reviewed by {reviewer}</sub>",
    ]
    return "\n".join(lines)


def review_payload(review: dict, sha: str) -> dict:
    comments = []
    for c in review.get("comments", []):
        item = {"path": c["path"], "line": c["line"], "side": "RIGHT", "body": render_comment(c)}
        if "start_line" in c:
            item.update(start_line=c["start_line"], start_side="RIGHT")
        comments.append(item)
    return {"commit_id": sha, "event": "COMMENT", "body": "", "comments": comments}


# ---------- Action ----------

def post(repo: str, pr: int, review: dict, dry_run: bool, reviewer: str) -> dict:
    validate(review)
    pull = gh([f"repos/{repo}/pulls/{pr}"])
    head = pull["head"]["sha"]
    if head != review["head_sha"]:
        raise ReviewError(
            f"PR head moved to {head[:7]} after the review read {review['head_sha'][:7]}; review the new commits first"
        )
    existing = find_summary(repo, pr)
    previous_count = 0
    if existing:
        m = COUNT_RE.search(existing["body"])
        previous_count = int(m.group(1)) if m else 1
    count = previous_count + 1

    unplaced: list[dict] = []
    payload = review_payload(review, head)
    result = {"pr": pr, "score": review["score"], "head": head, "inline": 0, "unplaced": 0, "summary": None}

    if dry_run:
        result["summary"] = render_summary(review, repo, count, unplaced, reviewer)
        result["review_payload"] = payload
        return result

    if payload["comments"]:
        try:
            gh([f"repos/{repo}/pulls/{pr}/reviews", "--method", "POST"], payload)
            result["inline"] = len(payload["comments"])
        except ReviewError:
            # One bad line rejects the whole review; place comments one at a time.
            for c, item in zip(review["comments"], payload["comments"]):
                single = {"commit_id": head, "event": "COMMENT", "body": "", "comments": [item]}
                try:
                    gh([f"repos/{repo}/pulls/{pr}/reviews", "--method", "POST"], single)
                    result["inline"] += 1
                except ReviewError:
                    unplaced.append(c)
    result["unplaced"] = len(unplaced)

    body = render_summary(review, repo, count, unplaced, reviewer)
    if existing:
        gh([f"repos/{repo}/issues/comments/{existing['id']}", "--method", "PATCH"], {"body": body})
        result["summary"] = existing["html_url"]
    else:
        made = gh([f"repos/{repo}/issues/{pr}/comments", "--method", "POST"], {"body": body})
        result["summary"] = made["html_url"]
    return result


def last_reviewed(repo: str, pr: int) -> dict:
    existing = find_summary(repo, pr)
    if not existing:
        return {"pr": pr, "reviewed_sha": None, "score": None}
    sha = SHA_RE.search(existing["body"])
    score = SCORE_RE.search(existing["body"])
    return {
        "pr": pr,
        "reviewed_sha": sha.group(1) if sha else None,
        "score": int(score.group(1)) if score else None,
        "url": existing["html_url"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True, help="OWNER/NAME")
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--review", help="path to review.json")
    parser.add_argument("--reviewer", default="Codex", help="name shown in the footer")
    parser.add_argument("--dry-run", action="store_true", help="print what would be posted")
    parser.add_argument("--last-reviewed", action="store_true", help="print the SHA and score of the last review")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if args.last_reviewed:
            out = last_reviewed(args.repo, args.pr)
        else:
            if not args.review:
                parser.error("--review is required unless --last-reviewed is set")
            with open(args.review, encoding="utf-8") as fh:
                review = json.load(fh)
            out = post(args.repo, args.pr, review, args.dry_run, args.reviewer)
    except ReviewError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
