"""Red-path tests for watch-pr: every exit code, driven by canned `ghpr --json` replies.

A fake `ghpr` on PATH serves one reply per call from a numbered sequence, so each test
states exactly what GitHub "said" on each poll.
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
WATCH = os.path.join(HERE, "watch-pr")

_loader = importlib.machinery.SourceFileLoader("ghpr", os.path.join(HERE, "ghpr"))
_spec = importlib.util.spec_from_loader("ghpr", _loader)
ghpr = importlib.util.module_from_spec(_spec)
_loader.exec_module(ghpr)

FAKE_GHPR = r"""#!/usr/bin/env bash
# Serve reply number k on the k-th call; past the end, repeat the last one.
d=$FAKE_GHPR_DIR
k=$(( $(cat "$d/count" 2>/dev/null || echo 0) + 1 )); echo "$k" > "$d/count"
echo "$*" >> "$d/args"
last=$(ls "$d" | sed -n 's/^\([0-9]*\)\..*/\1/p' | sort -n | tail -1)
[ "$k" -le "$last" ] || k=$last
if [ -f "$d/$k.err" ]; then cat "$d/$k.err" >&2; exit "$(cat "$d/$k.code")"; fi
cat "$d/$k.json"
"""

FAKE_GH = r"""#!/usr/bin/env bash
# The reads --until makes: the merge commit, then its failed statuses and push workflows.
echo "$*" >> "$FAKE_GHPR_DIR/gh_args"
[ -z "$FAKE_GH_ERR" ] || { echo "$FAKE_GH_ERR" >&2; exit 1; }
case $* in
  *baseRefName*) echo main ;;
  *branches/main/protection*) [ -n "$FAKE_GH_REQUIRED" ] || { echo "HTTP 404" >&2; exit 1; }; echo "$FAKE_GH_REQUIRED" ;;
  pr*) echo cccccccccc ;;
  *status*) [ -z "$FAKE_GH_FAILED" ] || echo "$FAKE_GH_FAILED" ;;
  *actions/runs*) [ -z "$FAKE_GH_RUNS" ] || echo "$FAKE_GH_RUNS" ;;
esac
"""


def reply(status="blocked", head="a" * 40, passed=(), pending=(), failed=(),
          ready=None, blocking=None):
    checks = {"pass": list(passed), "pending": list(pending), "fail": list(failed)}
    if blocking is None:
        blocking = ([f"{len(failed)} check(s) failing: {', '.join(failed)}"] if failed else []) + \
                   ([f"{len(pending)} check(s) pending"] if pending else [])
    if ready is None:
        ready = status in ("blocked", "ready") and not blocking
    return {"status": status, "number": 7, "title": "t", "state": status.upper(),
            "url": "https://github.com/acme/widgets/pull/7",
            "head": head, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
            "reviewDecision": None, "checks": checks,
            "check_counts": {k: len(v) for k, v in checks.items()},
            "reviews": [], "comments": [], "blocking": blocking, "ready": ready}


def error(code, text):
    return ("err", code, text)


def run(tmp_path, steps, *args, shell=None, pr="7", **gh):
    """Write the reply sequence, run watch-pr against the fake ghpr, return the result."""
    d = tmp_path / "replies"
    d.mkdir()
    for i, step in enumerate(steps, 1):
        if isinstance(step, tuple):
            (d / f"{i}.err").write_text(step[2])
            (d / f"{i}.code").write_text(str(step[1]))
        else:
            (d / f"{i}.json").write_text(json.dumps(step))
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "ghpr"
    fake.write_text(FAKE_GHPR)
    fake.chmod(0o755)
    (bindir / "gh").write_text(FAKE_GH)
    (bindir / "gh").chmod(0o755)
    env = dict(os.environ, FAKE_GHPR_DIR=str(d), PATH=f"{bindir}:{os.environ['PATH']}",
               FAKE_GH_ERR=gh.get("gh_err", ""), FAKE_GH_FAILED=gh.get("gh_failed", ""),
               FAKE_GH_RUNS=gh.get("gh_runs", ""), FAKE_GH_REQUIRED=gh.get("gh_required", ""))
    cmd = [WATCH, *([pr] if pr else []), "--interval", "0", *args]
    if shell:
        cmd = [shell, "-f", "-c", " ".join(cmd)]  # -f: no rc files, they reset PATH
    p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=30)
    p.polls = int((d / "count").read_text()) if steps else 0
    p.ghpr_args = (d / "args").read_text().splitlines() if steps else []
    p.last = p.stdout.strip().splitlines()[-1]
    return p


def test_stuck_vercel_status_is_not_waited_on(tmp_path):
    # The PR 3648 case: every real check green, Vercel's team status PENDING forever
    # because previews are off. The canned reply is what the real ghpr makes of that rollup.
    raw = {"number": 7, "title": "t", "state": "OPEN", "url": "u", "isDraft": False,
           "mergeable": "MERGEABLE", "mergeStateStatus": "BLOCKED",
           "reviewDecision": "REVIEW_REQUIRED", "reviews": [], "comments": [],
           "headRefOid": "a" * 40, "statusCheckRollup": [
               {"__typename": "StatusContext", "context": "Vercel Deployments – Some Team",
                "state": "PENDING"},
               {"__typename": "CheckRun", "name": "test", "status": "COMPLETED",
                "conclusion": "SUCCESS"}]}
    canned = ghpr.evaluate(raw)
    assert canned["checks"]["pending"] == []
    first = reply(pending=["test"])
    p = run(tmp_path, [first, canned])
    assert p.returncode == 0, p.stdout + p.stderr
    assert p.polls == 2
    assert "CHECKS DONE (1 passed), still open; ready=false: blocked by required review" in p.last
    assert "fix: ghpr 7 --json" in p.stderr


def test_checks_done_and_ready(tmp_path):
    p = run(tmp_path, [reply(status="ready", passed=["test", "lint"])])
    assert p.returncode == 0
    assert p.last.endswith("CHECKS DONE (2 passed), still open; ready=true: merge allowed")
    assert "fix:" not in p.stderr


def test_failed_check_exits_1_and_names_it(tmp_path):
    p = run(tmp_path, [reply(pending=["test"]),
                       reply(passed=["lint"], failed=["pytest", "typecheck"], pending=["e2e"])])
    assert p.returncode == 1
    assert p.last.endswith("FAILED: pytest, typecheck")
    assert "fix: gh pr checks 7" in p.stderr


REQUIRED = '{"strict": false, "contexts": ["pytest", "lint"]}'


def test_optional_failure_is_named_and_the_watch_goes_on(tmp_path):
    p = run(tmp_path, [reply(passed=["lint"], failed=["audit"], pending=["pytest"]),
                       reply(status="merged", passed=["lint", "pytest"], failed=["audit"])], gh_required=REQUIRED)
    assert p.returncode == 0 and p.polls == 2 and p.last.endswith("MERGED")
    assert "optional failed: audit waiting: pytest" in p.stdout.splitlines()[0]


def test_optional_failure_is_on_the_last_line_when_the_checks_are_done(tmp_path):
    p = run(tmp_path, [reply(passed=["lint", "pytest"], failed=["audit"])], gh_required=REQUIRED)
    assert p.returncode == 0
    assert "CHECKS DONE (2 passed), still open; optional failed: audit; ready=false" in p.last


def test_required_failure_beside_an_optional_one_exits_1(tmp_path):
    p = run(tmp_path, [reply(failed=["audit"], pending=["pytest"]), reply(failed=["audit", "pytest"])],
            gh_required=REQUIRED)
    assert p.returncode == 1 and p.polls == 2 and p.last.endswith("FAILED: pytest")


@pytest.mark.parametrize("unreadable", ["", "not json", '{"contexts": []}', '{"message": "Branch not protected"}'])
def test_every_failure_counts_when_the_required_list_is_unreadable(tmp_path, unreadable):
    p = run(tmp_path, [reply(failed=["audit"], pending=["pytest"])], gh_required=unreadable)
    assert p.returncode == 1 and p.last.endswith("FAILED: audit")


def test_until_true_waits_for_the_merge_past_an_optional_failure(tmp_path):
    done = reply(passed=["lint", "pytest"], failed=["audit"])
    p = run(tmp_path, [done, done, reply(status="merged")], "--until", "true", gh_required=REQUIRED)
    assert p.returncode == 0 and p.polls == 3 and p.last.endswith("REACHED after the merge")


def test_merged_exits_0(tmp_path):
    p = run(tmp_path, [reply(pending=["test"]), reply(status="merged", passed=["test"])])
    assert p.returncode == 0 and p.polls == 2
    assert p.last.endswith("MERGED")


def test_closed_exits_3(tmp_path):
    p = run(tmp_path, [reply(status="closed", passed=["test"])])
    assert p.returncode == 3
    assert "CLOSED without merging" in p.last


def test_gh_errors_in_a_row_exit_4_with_the_error(tmp_path):
    blip = error(4, "transient failure after 3 attempts: error connecting to api.github.com")
    p = run(tmp_path, [blip, blip, blip, reply(status="merged")])
    assert p.returncode == 4 and p.polls == 3
    assert "3 reads failed in a row (last ghpr exit 4)" in p.last
    assert "error connecting to api.github.com" in p.last
    assert "fix: gh auth status" in p.stderr


def test_errors_that_are_not_in_a_row_do_not_stop_the_watch(tmp_path):
    blip = error(4, "timeout")
    p = run(tmp_path, [blip, blip, reply(pending=["test"]), blip, blip, reply(status="merged")])
    assert p.returncode == 0 and p.polls == 6


def test_bad_json_counts_as_an_error(tmp_path):
    d_steps = [error(0, ""), error(0, ""), error(0, "")]  # exit 0, empty stdout
    p = run(tmp_path, d_steps)
    assert p.returncode == 4
    assert "unreadable ghpr output" in p.last


def test_head_change_exits_5(tmp_path):
    p = run(tmp_path, [reply(pending=["test"]),
                       reply(head="b" * 40, pending=["test"]),
                       reply(status="merged")])
    assert p.returncode == 5 and p.polls == 2
    assert p.last.endswith("HEAD CHANGED aaaaaaa -> bbbbbbb")
    assert "fix: a push landed" in p.stderr


def test_timeout_exits_2(tmp_path):
    p = run(tmp_path, [reply(pending=["test", "e2e"])], "--max-minutes", "0")
    assert p.returncode == 2 and p.polls == 1
    assert "TIMEOUT after 0 min; still pending: test, e2e" in p.last


def test_zero_checks_is_waiting_not_done(tmp_path):
    # Just after a push GitHub may report no checks yet. That is not "all done".
    p = run(tmp_path, [reply(), reply(pending=["test"]), reply(status="ready", passed=["test"])])
    assert p.returncode == 0 and p.polls == 3
    assert "CHECKS DONE (1 passed)" in p.last


def test_no_checks_at_all_ends_after_the_grace(tmp_path):
    p = run(tmp_path, [reply(status="ready")])
    assert p.returncode == 0 and p.polls == 3
    assert "NO CHECKS reported after 3 polls" in p.last


def test_ghpr_without_head_field_fails_loudly(tmp_path):
    old = reply(pending=["test"])
    del old["head"]
    p = run(tmp_path, [old])
    assert p.returncode == 4
    assert "no head SHA" in p.last


def test_repo_flag_reaches_ghpr(tmp_path):
    p = run(tmp_path, [reply(status="merged")], "--repo", "acme/widgets")
    assert p.ghpr_args == ["7 --repo acme/widgets --json"]


def test_json_mode_prints_one_object_per_line(tmp_path):
    p = run(tmp_path, [reply(pending=["test"]), reply(failed=["pytest"])], "--json")
    lines = [json.loads(x) for x in p.stdout.strip().splitlines()]
    assert [x["event"] for x in lines] == ["poll", "poll", "exit"]
    assert lines[0]["pending"] == ["test"] and lines[0]["optional_failed"] is None
    end = lines[-1]
    assert end["exit"] == 1 and p.returncode == 1
    assert end["outcome"] == "failed" and end["checks"]["fail"] == ["pytest"]
    assert end["fix"].startswith("gh pr checks 7") and end["head"] == "a" * 40


def test_usage_error_is_64_not_a_verdict(tmp_path):
    p = subprocess.run([WATCH, "--interval"], capture_output=True, text=True)
    assert p.returncode == 64


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh not installed")
def test_runs_the_same_when_started_from_zsh(tmp_path):
    # Claude Code's Bash tool runs zsh; the 2026-12-12 loop broke on zsh word splitting.
    p = run(tmp_path, [reply(pending=["a"]), reply(passed=["a"], failed=["b", "c"])], shell="zsh")
    assert p.returncode == 1
    assert p.last.endswith("FAILED: b, c")


# --until: wait for the merge, then for a state the caller's command reads.

def nth(tmp_path, n, before="exit 1"):
    """A command that runs `before` until its n-th run, then succeeds."""
    f = tmp_path / "runs"
    return f'echo x >> {f}; [ $(wc -l < {f}) -ge {n} ] && echo live && exit 0; {before}'


MERGED = reply(status="merged", passed=["test"])


def test_until_waits_for_the_merge_and_then_for_the_state(tmp_path):
    p = run(tmp_path, [reply(pending=["test"]), reply(status="ready", passed=["test"]), MERGED],
            "--until", nth(tmp_path, 3))
    assert p.returncode == 0, p.stdout + p.stderr
    assert p.polls == 3  # "checks done, still open" did not end the watch
    assert p.stdout.count("merged, not yet") == 2
    assert p.last == "watch-pr #7: REACHED after the merge: live"


def test_until_never_runs_the_command_when_a_check_fails(tmp_path):
    # A hand-written loop on the state alone stays silent here.
    p = run(tmp_path, [reply(failed=["pytest"])], "--until", f"touch {tmp_path}/ran")
    assert p.returncode == 1 and p.last.endswith("FAILED: pytest")
    assert not (tmp_path / "ran").exists()


def test_until_reports_a_failed_deploy_of_the_merge(tmp_path):
    p = run(tmp_path, [MERGED], "--until", "exit 1", gh_failed="Deploy - web")
    assert p.returncode == 1
    assert "FAILED on the merge commit ccccccc: Deploy - web" in p.last
    assert "repos/acme/widgets/commits/cccccccccc/status" in (tmp_path / "replies/gh_args").read_text()


def test_until_reports_a_failed_push_workflow_of_the_merge(tmp_path):
    p = run(tmp_path, [MERGED], "--until", "exit 1", gh_failed="Deploy - web", gh_runs="release")
    assert p.returncode == 1 and p.last.endswith("FAILED on the merge commit ccccccc: Deploy - web,release")
    assert "actions/runs?head_sha=cccccccccc&event=push" in (tmp_path / "replies/gh_args").read_text()


def test_until_with_no_failed_deploy_keeps_waiting(tmp_path):
    p = run(tmp_path, [MERGED], "--until", nth(tmp_path, 5))
    assert p.returncode == 0 and p.stdout.count("not yet") == 4


@pytest.mark.parametrize("command, why", [
    ("exit 3", "exit 3"),
    ("echo 'connection refused' >&2; exit 1", "connection refused"),
    ("no_such_program_here", "exit 127"),
    ("curl -s http://127.0.0.1:9/ | grep -q live", "curl"),  # -s alone hides the dead host
])
def test_until_command_that_errors_exits_4(tmp_path, command, why):
    p = run(tmp_path, [], "--until", command, pr=None)
    assert p.returncode == 4, p.stdout + p.stderr
    assert p.stdout.count("read failed") == 3
    assert why in p.last


def test_until_errors_that_are_not_in_a_row_do_not_stop_it(tmp_path):
    f = tmp_path / "n"
    p = run(tmp_path, [], "--until",
            f"echo x >> {f}; case $(wc -l < {f}) in 3) exit 1;; 6) exit 0;; *) exit 9;; esac", pr=None)
    assert p.returncode == 0, p.stdout


def test_until_unreadable_merge_commit_exits_4(tmp_path):
    p = run(tmp_path, [MERGED], "--until", "exit 1", gh_err="HTTP 502")
    assert p.returncode == 4 and "cannot read the merge commit: HTTP 502" in p.last


def test_until_stops_when_nobody_merges(tmp_path):
    p = run(tmp_path, [reply(passed=["test"], blocking=["required review"])], "--until", "exit 0")
    assert p.returncode == 1 and p.polls == 3
    assert "NOT MERGED: CHECKS DONE (1 passed), still open after 3 polls; blocked by required review" in p.last
    assert "checks done, blocked by: required review" in p.stdout.splitlines()[0]


def test_until_timeout_exits_2(tmp_path):
    p = run(tmp_path, [], "--until", "echo building; exit 1", "--max-minutes", "0", pr=None)
    assert p.returncode == 2 and "the --until state is not reached: building" in p.last


def test_until_json_without_a_pr(tmp_path):
    p = run(tmp_path, [], "--until", nth(tmp_path, 2), "--json", pr=None)
    lines = [json.loads(x) for x in p.stdout.strip().splitlines()]
    assert [x["event"] for x in lines] == ["poll", "exit"]
    assert lines[-1]["outcome"] == "reached" and lines[-1]["pr"] is None


@pytest.mark.parametrize("command", ["psql x 2>/dev/null", "psql x &>/dev/null", "psql x 2>&1 | grep 1", "(psql x)2>/dev/null"])
def test_until_refuses_a_command_that_hides_its_errors(command):
    p = subprocess.run([WATCH, "--until", command], capture_output=True, text=True)
    assert p.returncode == 64 and "must not redirect stderr" in p.stderr


def test_until_allows_a_comparison_that_only_looks_like_a_redirect(tmp_path):
    p = run(tmp_path, [], "--until", "echo 1 9 | awk '$2>5{ok=1} END{exit !ok}'", pr=None)
    assert p.returncode == 0, p.stderr


def test_no_pr_and_no_until_is_a_usage_error():
    assert subprocess.run([WATCH], capture_output=True).returncode == 64
