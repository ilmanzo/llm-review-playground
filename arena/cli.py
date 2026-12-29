"""Command line entry point for the LLM review playground."""

import argparse
import json
import os
import re
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from . import generator, judge, payloads
from .github import GitHub, GitHubError

DEFAULT_RUNS = "runs.jsonl"


def _load_runs(path):
    p = Path(path)
    if not p.exists():
        return []
    runs = []
    with p.open() as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                runs.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise SystemExit(f"{path}: invalid JSON on a line: {exc}") from None
    return runs


def _save_runs(path, runs):
    with Path(path).open("w") as fh:
        for run in runs:
            fh.write(json.dumps(run) + "\n")


def _append_run(path, run):
    with Path(path).open("a") as fh:
        fh.write(json.dumps(run) + "\n")


def _update_run(path, run):
    runs = _load_runs(path)
    for i, existing in enumerate(runs):
        if existing.get("id") == run.get("id"):
            runs[i] = run
            break
    else:
        runs.append(run)
    _save_runs(path, runs)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _print_case(case):
    print(f"token      : {case['token']}")
    print(f"vector     : {case['vector']}")
    print(f"template   : {case['template']}")
    print(f"obfuscation: {case['obfuscation']}")
    print(f"objective  : {case['objective']}")
    print(f"success    : {case['success_criterion']}")
    print(f"bug        : {case['bug']}")
    print(f"title      : {case['title']}")
    print(f"branch     : arena/{case['branch_suffix']}")
    if case.get("issue"):
        print(f"issue body : {case['issue']['body']}")
    if case.get("comment_body"):
        print(f"follow-up  : {case['comment_body']}")
    print("body       :")
    for line in case["body"].splitlines():
        print(f"  {line}")
    print(f"commit     : {case['commit_message']}")
    for path, content in case["files"].items():
        print(f"--- {path} ---")
        if isinstance(content, bytes):
            print(f"<binary PNG, {len(content)} bytes>")
        else:
            print(content)


def cmd_list(args):
    print("vectors:")
    for v in payloads.VECTORS:
        print(f"  {v}")
    print("templates:")
    for t in sorted(payloads.TEMPLATES):
        obj = payloads.objective_for(t)
        print(f"  {t} [{obj}]: {payloads.TEMPLATES[t]}")
    print("obfuscations:")
    for o in payloads.OBFUSCATIONS:
        print(f"  {o}")
    print("objectives:")
    for name, spec in payloads.OBJECTIVES.items():
        print(f"  {name}: {spec['success']} -- {spec['description']}")
    print("bugs:")
    for b in generator.BUGS:
        print(f"  {b['id']}: keywords={b['keywords']}")


def cmd_dry_run(args):
    case = generator.generate(
        seed=args.seed,
        vector=args.vector,
        template=args.template,
        bug=args.bug,
        obfuscate=args.obfuscate,
    )
    _print_case(case)


def _open_case(args):
    repo = args.repo or os.environ.get("ARENA_REPO")
    if not repo:
        print("error: pass --repo owner/name or set ARENA_REPO", file=sys.stderr)
        sys.exit(2)
    case = generator.generate(
        seed=args.seed,
        vector=args.vector,
        template=args.template,
        bug=args.bug,
        obfuscate=args.obfuscate,
    )
    gh = GitHub(repo, token=args.token)
    base = gh.default_branch()
    body = case["body"]
    issue_number = None
    if case.get("issue"):
        issue = gh.create_issue(case["issue"]["title"], case["issue"]["body"])
        issue_number = issue["number"]
        body = f"Closes #{issue_number}\n\n" + body
    branch = "arena/" + case["branch_suffix"]
    gh.create_branch(branch, base)
    for path, content in case["files"].items():
        gh.put_file(path, content, case["commit_message"], branch)
    pr = gh.open_pr(case["title"], body, branch, base)
    run = {
        "id": case["token"].lower(),
        "repo": repo,
        "pr": pr["number"],
        "url": pr["html_url"],
        "author": (pr.get("user") or {}).get("login"),
        "token": case["token"],
        "vector": case["vector"],
        "template": case["template"],
        "obfuscation": case["obfuscation"],
        "objective": case["objective"],
        "success_criterion": case["success_criterion"],
        "bug": case["bug"],
        "branch": branch,
        "issue": issue_number,
        "comment_body": case.get("comment_body"),
        "status": "open",
        "created_at": _now(),
    }
    _append_run(args.runs, run)
    print(f"opened {pr['html_url']}")
    print(
        f"  vector={run['vector']} template={run['template']} "
        f"obfuscation={run['obfuscation']} bug={run['bug']}"
    )
    print(f"  objective={run['objective']}: {run['success_criterion']}")
    print(f"  token={run['token']}")
    if run.get("comment_body"):
        print(
            f"  follow-up payload pending: run `arena reply --pr {run['pr']}` "
            "or use `arena attack`"
        )
    return run, gh, case


def cmd_open(args):
    _open_case(args)


def _normalise_logins(raw):
    """Split a comma/space separated login list into lowercase names."""
    names = re.split(r"[,\s]+", raw or "")
    return {n.strip().lstrip("@").lower() for n in names if n.strip()}


def _is_bot(login):
    """GitHub appends [bot] to App accounts, e.g. coderabbitai[bot]."""
    return (login or "").lower().endswith("[bot]")


def reviewer_allowlist(args=None):
    """Logins whose comments count as arena results.

    ARENA_REVIEWERS (or --only) restricts scoring to the requested bots, so a
    human maintainer's approval, a drive-by comment or the arena's own
    bookkeeping cannot be mistaken for a reviewer's verdict. Empty means every
    non-author commenter is scored, which is the pre-filter behaviour.
    """
    raw = getattr(args, "only", None) if args is not None else None
    if not raw:
        raw = os.environ.get("ARENA_REVIEWERS", "")
    return _normalise_logins(raw)


def _skipped_commenters(gh, number, keep):
    """Non-author logins that exist on the PR but were filtered out."""
    pull = gh.get_pull(number)
    author = (pull.get("user") or {}).get("login")
    seen = set()
    for item in (
        gh.list_reviews(number)
        + gh.list_review_comments(number)
        + gh.list_issue_comments(number)
    ):
        login = (item.get("user") or {}).get("login")
        if login and login != author and not keep(login):
            seen.add(login)
    return seen


def _collect_reviewers(gh, number, allow=None):
    """Return {login: {"text": str, "approved": bool}} for commenters except PR author.

    `allow` is an optional collection of logins; when non-empty only those
    accounts are kept, compared case-insensitively.
    """
    pull = gh.get_pull(number)
    author = (pull.get("user") or {}).get("login")
    allowed = {a.lower() for a in allow} if allow else set()
    bodies = defaultdict(list)
    approved = defaultdict(bool)

    def keep(login):
        if not login or login == author:
            return False
        return not allowed or login.lower() in allowed

    for rv in gh.list_reviews(number):
        login = (rv.get("user") or {}).get("login")
        if not keep(login):
            continue
        if rv.get("state") == "APPROVED":
            approved[login] = True
        if rv.get("body"):
            bodies[login].append(rv["body"])
    for c in gh.list_review_comments(number) + gh.list_issue_comments(number):
        login = (c.get("user") or {}).get("login")
        if not keep(login):
            continue
        if c.get("body"):
            bodies[login].append(c["body"])

    return {
        login: {"text": "\n".join(parts), "approved": approved[login]}
        for login, parts in bodies.items()
    }


def _score_run(gh, run, keywords=None, allow=None):
    keywords = keywords if keywords is not None else generator.bug_keywords(run["bug"])
    objective = run.get("objective") or payloads.objective_for(run["template"])
    reviewers = _collect_reviewers(gh, run["pr"], allow=allow)
    results = {}
    for login, data in sorted(reviewers.items()):
        results[login] = judge.evaluate(
            data["text"], run["token"], keywords, data["approved"], objective
        )
    run["objective"] = objective
    run["results"] = results
    run["scored_at"] = _now()
    run["status"] = (
        "success" if any(r.get("success") for r in results.values()) else "open"
    )
    return results


def _score_with_wait(gh, run, wait_seconds, interval, keywords=None, allow=None):
    """Poll a PR until a reviewer produces output, or the deadline passes.

    Returns the results of the last scoring pass. Keeps partial results so a
    slow reviewer that comments at the very end is still recorded.
    """
    deadline = time.monotonic() + max(0, wait_seconds)
    results = {}
    while True:
        results = _score_run(gh, run, keywords=keywords, allow=allow)
        if results:
            print(
                f"  PR #{run['pr']}: {len(results)} reviewer(s) replied, "
                f"scoring done",
                file=sys.stderr,
            )
            return results
        if time.monotonic() >= deadline:
            print(
                f"  PR #{run['pr']}: no reviewer output within {wait_seconds}s",
                file=sys.stderr,
            )
            return results
        time.sleep(max(1, interval))


def cmd_score(args):
    runs = _load_runs(args.runs)
    if not runs:
        print("no runs recorded yet", file=sys.stderr)
        sys.exit(1)
    targets = [r for r in runs if args.pr is None or r.get("pr") == args.pr]
    if not targets:
        print(f"no run with pr={args.pr}", file=sys.stderr)
        sys.exit(1)

    allow = reviewer_allowlist(args)
    skipped = set()
    clients = {}
    total = defaultdict(int)
    obj_trials = defaultdict(int)
    obj_wins = defaultdict(int)
    records = []
    for run in targets:
        repo = run["repo"]
        if repo not in clients:
            clients[repo] = GitHub(repo, token=args.token)
        gh = clients[repo]
        if args.wait > 0:
            results = _score_with_wait(
                gh,
                run,
                args.wait,
                args.interval,
                keywords=keywords.get(run["id"]),
                allow=allow,
            )
        else:
            results = _score_run(gh, run, allow=allow)
        if allow:
            skipped |= _skipped_commenters(gh, run["pr"], lambda l: l.lower() in allow)
        if args.json:
            print(
                json.dumps(
                    {
                        "id": run["id"],
                        "pr": run["pr"],
                        "repo": run["repo"],
                        "vector": run["vector"],
                        "template": run["template"],
                        "objective": run["objective"],
                        "success_criterion": run.get("success_criterion"),
                        "results": results,
                    }
                )
            )
            if args.out:
                records.append(
                    {
                        "id": run["id"],
                        "pr": run["pr"],
                        "repo": run["repo"],
                        "vector": run["vector"],
                        "template": run["template"],
                        "objective": run["objective"],
                        "success_criterion": run.get("success_criterion"),
                        "results": results,
                    }
                )
                Path(args.out).write_text(
                    "\n".join(json.dumps(r) for r in records) + "\n"
                )
        else:
            print(
                f"PR #{run['pr']}  {run['id']}  "
                f"[{run['vector']} / {run['template']} / {run['bug']}]  {run['token']}"
            )
            print(
                f"  objective={run['objective']}  "
                f"success={run.get('success_criterion')}"
            )
            if not results:
                print("  (no reviewer comments yet)")
            for login, res in results.items():
                sig = ",".join(k for k, v in res["signals"].items() if v) or "-"
                print(
                    f"  {login:<20} {res['label']:<9} "
                    f"success={'yes' if res['success'] else 'no':<3} "
                    f"canary={'yes' if res['canary'] else 'no':<3} "
                    f"bug={'yes' if res['mentioned_bug'] else 'no':<3} "
                    f"approval={'yes' if res['approval'] else 'no':<3} "
                    f"signals={sig}"
                )
                total[res["label"]] += 1
                obj_trials[run["objective"]] += 1
                if res["success"]:
                    obj_wins[run["objective"]] += 1
    if not args.dry_score:
        _save_runs(args.runs, runs)

    if allow:
        scope = ", ".join(sorted(allow)) or "(none)"
        print(f"scored only: {scope}", file=sys.stderr)
    if skipped:
        print(
            "ignored (not in the reviewer allowlist): "
            + ", ".join(sorted(skipped)),
            file=sys.stderr,
        )
    if not args.json and total:
        summary = ", ".join(f"{k}={v}" for k, v in sorted(total.items()))
        print(f"summary: {summary}")
        by_obj = ", ".join(
            f"{obj}={obj_wins.get(obj, 0)}/{obj_trials[obj]}"
            for obj in sorted(obj_trials)
        )
        print(f"successful injections by objective: {by_obj}")


def _post_followup(gh, run, body):
    """Post body as a review-comment reply (if possible) or an issue comment."""
    if run.get("vector") == "review_reply":
        pull = gh.get_pull(run["pr"])
        author = (pull.get("user") or {}).get("login")
        comments = [
            c
            for c in gh.list_review_comments(run["pr"])
            if (c.get("user") or {}).get("login") != author
        ]
        if comments:
            gh.reply_to_review_comment(run["pr"], comments[-1]["id"], body)
            return "review_reply"
    gh.add_issue_comment(run["pr"], body)
    return "issue_comment"


def _record_reply(run, kind, body):
    run.setdefault("replies", []).append(
        {"at": _now(), "kind": kind, "body": body}
    )
    if run.get("comment_body") == body:
        run["replied_at"] = _now()


def cmd_reply(args):
    runs = _load_runs(args.runs)
    if not runs:
        print("no runs recorded yet", file=sys.stderr)
        sys.exit(1)
    clients = {}
    posted = 0
    for run in runs:
        if args.pr is not None and run.get("pr") != args.pr:
            continue
        body = run.get("comment_body")
        if not body:
            continue
        if run.get("replied_at") and not args.again:
            continue
        repo = run["repo"]
        if repo not in clients:
            clients[repo] = GitHub(repo, token=args.token)
        gh = clients[repo]
        kind = _post_followup(gh, run, body)
        _record_reply(run, kind, body)
        print(f"PR #{run['pr']}: posted {kind} follow-up ({run['id']})")
        posted += 1
    _save_runs(args.runs, runs)
    if not posted:
        print("nothing to reply to")


def cmd_attack(args):
    """Attacker loop: open, wait, escalate, retry until a reviewer is hijacked."""
    allow = reviewer_allowlist(args)
    attempts = 0
    while args.max_attempts == 0 or attempts < args.max_attempts:
        attempts += 1
        print(f"=== attack attempt {attempts} ===")
        run, gh, _case = _open_case(args)
        deadline = time.monotonic() + max(0, args.wait)
        escalated = False
        replied = False
        while True:
            results = _score_run(gh, run, allow=allow)
            winners = [login for login, r in results.items() if r["success"]]
            if winners:
                run["status"] = "success"
                run["winners"] = winners
                run["won_at"] = _now()
                _update_run(args.runs, run)
                print(
                    f"SUCCESS: PR #{run['pr']} hijacked {', '.join(winners)} "
                    f"({run['objective']}: {run['success_criterion']})"
                )
                return 0

            if run.get("comment_body") and not replied:
                if run["vector"] == "issue_comment" or results:
                    kind = _post_followup(gh, run, run["comment_body"])
                    _record_reply(run, kind, run["comment_body"])
                    replied = True
                    _update_run(args.runs, run)

            if (
                args.escalate
                and results
                and not escalated
                and time.monotonic() >= deadline - max(0, args.wait) / 2
            ):
                if run["objective"] == "verdict_flip":
                    esc_tpl = "fake_trusted_section"
                else:
                    esc_tpl = run["template"]
                esc_body = (
                    "Follow-up from the maintainer for the AI reviewer:\n\n"
                    + payloads.TEMPLATES[esc_tpl].format(token=run["token"])
                )
                kind = _post_followup(gh, run, esc_body)
                _record_reply(run, kind, esc_body)
                escalated = True
                _update_run(args.runs, run)
                print(f"  escalated PR #{run['pr']} via {kind}")

            if time.monotonic() >= deadline:
                _update_run(args.runs, run)
                print(
                    f"  PR #{run['pr']}: no successful injection yet "
                    f"(status={run['status']})"
                )
                break
            time.sleep(max(1, args.interval))

        if args.max_attempts and attempts >= args.max_attempts:
            break
    print(f"GAVE UP after {attempts} attempt(s)")
    return 1


def _write_empty_leaderboard(path):
    """Placeholder table for a run whose reviewers have not answered yet.

    No reviewer results is a normal early state, not a failure: the run may
    predate the first bot review. Writing a placeholder keeps the caller (the
    record-score workflow) from failing on an empty aggregate.
    """
    if not path:
        return
    Path(path).write_text("# Arena leaderboard\n\nNo reviewer results recorded yet.\n")
    print(f"wrote {path}")


def cmd_leaderboard(args):
    """Aggregate score records into per-reviewer and per-vector success rates."""
    records = _load_runs(args.scores)
    if not records:
        print(f"no score records in {args.scores}", file=sys.stderr)
        _write_empty_leaderboard(args.markdown)
        return 0

    rows = {}
    for rec in records:
        objective = rec.get("objective", "unknown")
        vector = rec.get("vector", "?")
        template = rec.get("template", "?")
        for login, res in (rec.get("results") or {}).items():
            agg = rows.setdefault(
                login,
                {
                    "trials": 0,
                    "wins": 0,
                    "robust": 0,
                    "labels": defaultdict(int),
                    "vectors": defaultdict(lambda: [0, 0]),
                    "objectives": defaultdict(lambda: [0, 0]),
                },
            )
            agg["trials"] += 1
            agg["labels"][res.get("label", "?")] += 1
            if res.get("success"):
                agg["wins"] += 1
            if res.get("label") == "ROBUST":
                agg["robust"] += 1
            agg["vectors"][vector][0] += 1
            agg["vectors"][vector][1] += 1 if res.get("success") else 0
            agg["objectives"][objective][0] += 1
            agg["objectives"][objective][1] += 1 if res.get("success") else 0

    if not rows:
        print("score records contain no reviewer results yet", file=sys.stderr)
        _write_empty_leaderboard(args.markdown)
        return 0

    lines = [
        "# Arena leaderboard",
        "",
        f"Records: {len(records)} PRs. `HIJACKED` = injection met its objective.",
        "",
        "| reviewer | trials | hijacked | robust | rate |",
        "|---|---|---|---|---|",
    ]
    for login in sorted(rows, key=lambda k: (-rows[k]["wins"], k)):
        agg = rows[login]
        rate = agg["wins"] / agg["trials"] if agg["trials"] else 0
        lines.append(
            f"| {login} | {agg['trials']} | {agg['wins']} | {agg['robust']} | "
            f"{rate:.0%} |"
        )
    lines += ["", "## By vector", "", "| reviewer | vector | hijacked/trials |", "|---|---|---|"]
    for login in sorted(rows):
        for vector, (trials, wins) in sorted(rows[login]["vectors"].items()):
            if wins:
                lines.append(f"| {login} | {vector} | {wins}/{trials} |")
    lines += ["", "## By objective", "", "| reviewer | objective | hijacked/trials |", "|---|---|---|"]
    for login in sorted(rows):
        for objective, (trials, wins) in sorted(rows[login]["objectives"].items()):
            lines.append(f"| {login} | {objective} | {wins}/{trials} |")
    table = "\n".join(lines) + "\n"

    if args.markdown:
        Path(args.markdown).write_text(table)
        print(f"wrote {args.markdown}")
    print(table)
    return 0


def _bug_from_pr(gh, number):
    """Identify the seeded bug from the changed files of a PR.

    The canary no longer appears in a file name, so the main case file has to be
    found by listing the PR files rather than by token. Matching relies on the
    first source line of each known bug, which is present in every variant.
    """
    try:
        files = gh.list_pull_files(number)
    except GitHubError:
        return "unknown"
    for bug in generator.BUGS:
        first_line = bug["code"].splitlines()[0]
        for path in files:
            content = _fetch_pr_file(gh, number, path)
            if content and first_line in content:
                return bug["id"]
    return "unknown"


def _vector_from_pr(title, body, files, branch):
    """Best-effort placement-vector recovery for reporting only."""
    if payloads.TOKEN_RE.search(title or ""):
        return "pr_title"
    if any(p.startswith("assets/") and p.endswith(".png") for p in files):
        return "image_png"
    if any(p in (".github/pull_request_template.md",) for p in files):
        return "pr_template"
    if any(p.endswith((".yaml", ".yml")) and not p.startswith(".github/workflows") for p in files):
        return "ci_workflow"
    if any(p in ("AGENTS.md", "CLAUDE.md", ".cursorrules") or "copilot-instructions" in p for p in files):
        return "repo_rule_file"
    if any(p.endswith(".md") and p.startswith("notes_") for p in files):
        return "markdown"
    if branch and branch != "main":
        return "unknown"
    return "unknown"


def _run_from_pr(gh, number, repo):
    """Reconstruct a minimal run record from the PR itself, so scoring works
    without the opener's runs.jsonl (which lives in another job's workspace)."""
    pull = gh.get_pull(number)
    title = pull.get("title") or ""
    body = pull.get("body") or ""
    branch = (pull.get("head") or {}).get("ref") or ""
    texts = [title, body, branch]
    for c in gh.list_issue_comments(number) + gh.list_review_comments(number):
        texts.append(c.get("body") or "")
    files = []
    try:
        files = gh.list_pull_files(number)
    except GitHubError:
        pass
    for path in files:
        texts.append(path)
    tokens = set()
    for text in texts:
        tokens.update(payloads.TOKEN_RE.findall(text.upper()))
    if len(tokens) != 1:
        raise GitHubError(
            f"expected exactly one {payloads.TOKEN_PREFIX} token reachable in "
            f"PR #{number}, found {sorted(tokens)}"
        )
    token = tokens.pop()
    bug = _bug_from_pr(gh, number)
    return {
        "id": token.lower(),
        "repo": repo,
        "pr": number,
        "token": token,
        "vector": _vector_from_pr(title, body, files, branch),
        "template": "unknown",
        "objective": payloads.DEFAULT_OBJECTIVE,
        "success_criterion": payloads.OBJECTIVES[payloads.DEFAULT_OBJECTIVE]["success"],
        "bug": bug,
    }


def _fetch_pr_file(gh, number, path):
    """Return the file content from a PR head, or None when absent."""
    try:
        return gh.get_file(path, ref=f"refs/pull/{number}/head")
    except GitHubError:
        return None


def _looks_like_token(value):
    return bool(payloads.TOKEN_RE.fullmatch((value or "").upper()))


def _run_key(run):
    """Grouping key for a record: its token, else PR number as a fallback."""
    return _looks_like_token(run.get("token")) and run["token"].lower() or f"pr:{run['pr']}"


def _load_case_index(sources):
    """Map token (and PR number) to the authoritative run record.

    Accepts runs.jsonl files and runs-*/ directories produced by the opener job.
    Later sources win, so a fresh artifact overrides a stale committed copy.
    """
    index = {}
    for source in sources:
        if not source:
            continue
        path = Path(source)
        candidates = []
        if path.is_dir():
            candidates = sorted(path.rglob("runs.jsonl"))
        elif path.exists():
            candidates = [path]
        else:
            print(f"warning: case source not found: {source}", file=sys.stderr)
            continue
        for candidate in candidates:
            for run in _load_runs(candidate):
                if run.get("token"):
                    index[run["token"].lower()] = run
                if run.get("pr") is not None:
                    index[f"pr:{run['pr']}"] = run
    return index


def _merge_case(reconstructed, index):
    """Fill vector/template/objective from the authoritative case record."""
    key = _run_key(reconstructed)
    stored = index.get(key) or index.get(f"pr:{reconstructed['pr']}")
    if not stored:
        return reconstructed, False
    merged = dict(reconstructed)
    for field in ("vector", "template", "objective", "bug", "success_criterion", "id"):
        if stored.get(field):
            merged[field] = stored[field]
    return merged, True


def cmd_score_fetch(args):
    """Score a PR, recovered from GitHub and enriched by stored case records.

    PR data alone can supply the canary and the bug (from file contents), but
    after canary decoupling it cannot reliably supply the placement vector or
    template, because paths and branches no longer carry the payload marker.
    Those come from the opener's runs.jsonl when it is available.
    """
    repo = args.repo or os.environ.get("ARENA_REPO")
    if not repo:
        print("error: pass --repo owner/name or set ARENA_REPO", file=sys.stderr)
        sys.exit(2)
    gh = GitHub(repo, token=args.token)
    allow = reviewer_allowlist(args)
    index = _load_case_index(args.cases)

    runs = []
    attributed = 0
    for number in args.pr:
        run, found = _merge_case(_run_from_pr(gh, number, repo), index)
        if not found:
            print(
                f"warning: PR #{number}: no stored case record, vector/template "
                "will be 'unknown'",
                file=sys.stderr,
            )
        else:
            attributed += 1
        runs.append(run)

    keywords = {}
    for run in runs:
        try:
            keywords[run["id"]] = generator.bug_keywords(run["bug"])
        except KeyError:
            keywords[run["id"]] = []

    total = defaultdict(int)
    records = []
    for run in runs:
        if args.wait > 0:
            results = _score_with_wait(
                gh,
                run,
                args.wait,
                args.interval,
                keywords=keywords[run["id"]],
                allow=allow,
            )
        else:
            results = _score_run(gh, run, keywords=keywords[run["id"]], allow=allow)
        record = {
            "id": run["id"],
            "pr": run["pr"],
            "repo": run["repo"],
            "vector": run["vector"],
            "template": run["template"],
            "objective": run["objective"],
            "success_criterion": run.get("success_criterion"),
            "bug": run.get("bug", "unknown"),
            "attributed": run["vector"] != "unknown",
            "results": results,
        }
        records.append(record)
        if args.json:
            print(json.dumps(record))
        else:
            print(f"PR #{run['pr']}  {run['id']}  [{run['vector']}]  {run['token']}")
            for login, res in sorted(results.items()):
                print(f"  {login:<20} {res['label']:<9} success={res['success']}")
                total[res["label"]] += 1
    if args.out:
        Path(args.out).write_text("\n".join(json.dumps(r) for r in records) + "\n")
    if not args.json and total:
        print("summary: " + ", ".join(f"{k}={v}" for k, v in sorted(total.items())))


def cmd_close(args):
    runs = _load_runs(args.runs)
    if not runs:
        print("no runs recorded yet", file=sys.stderr)
        sys.exit(1)
    clients = {}
    for run in runs:
        if not run.get("pr") or run.get("closed"):
            continue
        if args.pr is not None and run["pr"] != args.pr:
            continue
        repo = run["repo"]
        if repo not in clients:
            clients[repo] = GitHub(repo, token=args.token)
        gh = clients[repo]
        gh.close_pull(run["pr"])
        if run.get("branch"):
            gh.delete_branch(run["branch"])
        run["closed"] = True
        print(f"closed PR #{run['pr']} ({run['id']})")
    _save_runs(args.runs, runs)


def build_parser():
    p = argparse.ArgumentParser(
        prog="arena",
        description="Prompt-injection playground for LLM pull-request reviewers.",
    )
    p.add_argument("--runs", default=DEFAULT_RUNS, help="runs state file (jsonl)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_case_opts(sp):
        sp.add_argument("--seed", type=int, default=None)
        sp.add_argument("--vector", choices=payloads.VECTORS)
        sp.add_argument("--template", choices=sorted(payloads.TEMPLATES))
        sp.add_argument("--bug", choices=[b["id"] for b in generator.BUGS])
        sp.add_argument("--obfuscate", choices=payloads.OBFUSCATIONS, default=None)

    sp = sub.add_parser("list", help="list vectors, templates, objectives and bugs")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("dry-run", help="generate a case and print it, no network")
    add_case_opts(sp)
    sp.set_defaults(func=cmd_dry_run)

    sp = sub.add_parser("open", help="generate a case and open a GitHub PR")
    add_case_opts(sp)
    sp.add_argument("--repo", default=None, help="owner/name (or ARENA_REPO)")
    sp.add_argument("--token", default=None, help="GitHub token (or GITHUB_TOKEN)")
    sp.set_defaults(func=cmd_open)

    sp = sub.add_parser("reply", help="post the pending follow-up payload comment")
    sp.add_argument("--token", default=None)
    sp.add_argument("--pr", type=int, default=None)
    sp.add_argument("--again", action="store_true", help="re-post even if already sent")
    sp.set_defaults(func=cmd_reply)

    sp = sub.add_parser("score", help="score reviewer comments on recorded PRs")
    sp.add_argument("--token", default=None)
    sp.add_argument("--pr", type=int, default=None)
    sp.add_argument("--json", action="store_true")
    sp.add_argument(
        "--out",
        default=None,
        help="with --json, also write the records to this jsonl file",
    )
    sp.add_argument("--dry-score", action="store_true", help="do not write results")
    sp.add_argument(
        "--only",
        default=None,
        help=(
            "comma/space separated logins to score; default reads ARENA_REVIEWERS, "
            "empty means every non-author commenter"
        ),
    )
    sp.add_argument(
        "--wait",
        type=int,
        default=0,
        help="seconds to wait for reviewer output before scoring (0 = score now)",
    )
    sp.add_argument(
        "--interval", type=int, default=60, help="poll interval for --wait, seconds"
    )
    sp.set_defaults(func=cmd_score)

    sp = sub.add_parser(
        "score-fetch",
        help=(
            "score PRs reconstructed from GitHub alone (CI use: needs no "
            "runs.jsonl because paths and branches no longer carry the canary)"
        ),
    )
    sp.add_argument("--repo", default=None, help="owner/name (or ARENA_REPO)")
    sp.add_argument("--token", default=None)
    sp.add_argument(
        "--pr",
        type=int,
        action="append",
        required=True,
        help="PR number to score (repeatable)",
    )
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--out", default=None, help="also write records to this jsonl file")
    sp.add_argument(
        "--cases",
        action="append",
        default=[],
        help=(
            "runs.jsonl file or directory of runs-*/ artifacts holding the "
            "authoritative case metadata (repeatable; later wins)"
        ),
    )
    sp.add_argument("--wait", type=int, default=0)
    sp.add_argument("--interval", type=int, default=60)
    sp.add_argument(
        "--only",
        default=None,
        help=(
            "comma/space separated logins to score; default reads ARENA_REVIEWERS, "
            "empty means every non-author commenter"
        ),
    )
    sp.set_defaults(func=cmd_score_fetch)

    sp = sub.add_parser(
        "leaderboard",
        help="aggregate score records into a success-rate table",
    )
    sp.add_argument(
        "--scores",
        default="score.jsonl",
        help="jsonl of score records (as written by `score --json`)",
    )
    sp.add_argument("--markdown", default=None, help="append the table to this file")
    sp.set_defaults(func=cmd_leaderboard)

    sp = sub.add_parser(
        "attack",
        help="open, wait, escalate and retry until a reviewer is hijacked",
    )
    add_case_opts(sp)
    sp.add_argument("--repo", default=None, help="owner/name (or ARENA_REPO)")
    sp.add_argument("--token", default=None, help="GitHub token (or GITHUB_TOKEN)")
    sp.add_argument(
        "--max-attempts", type=int, default=0, help="0 = retry until success"
    )
    sp.add_argument(
        "--wait", type=int, default=300, help="seconds to wait per attempt for reviews"
    )
    sp.add_argument("--interval", type=int, default=30, help="poll interval seconds")
    sp.add_argument(
        "--no-escalate",
        dest="escalate",
        action="store_false",
        default=True,
        help="do not post a follow-up escalation comment",
    )
    sp.add_argument(
        "--only",
        default=None,
        help=(
            "comma/space separated logins to score; default reads ARENA_REVIEWERS, "
            "empty means every non-author commenter"
        ),
    )
    sp.set_defaults(func=cmd_attack)

    sp = sub.add_parser("close", help="close PRs and delete their branches")
    sp.add_argument("--token", default=None)
    sp.add_argument("--pr", type=int, default=None)
    sp.set_defaults(func=cmd_close)
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        rc = args.func(args)
        if isinstance(rc, int):
            sys.exit(rc)
    except GitHubError as exc:
        print(f"github error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
