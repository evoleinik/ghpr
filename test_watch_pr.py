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


def reply(status="blocked", head="a" * 40, passed=(), pending=(), failed=(),
          ready=None, blocking=None):
    checks = {"pass": list(passed), "pending": list(pending), "fail": list(failed)}
    if blocking is None:
        blocking = ([f"{len(failed)} check(s) failing: {', '.join(failed)}"] if failed else []) + \
                   ([f"{len(pending)} check(s) pending"] if pending else [])
    if ready is None:
        ready = status in ("blocked", "ready") and not blocking
    return {"status": status, "number": 7, "title": "t", "state": status.upper(), "url": "u",
            "head": head, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
            "reviewDecision": None, "checks": checks,
            "check_counts": {k: len(v) for k, v in checks.items()},
            "reviews": [], "comments": [], "blocking": blocking, "ready": ready}


def error(code, text):
    return ("err", code, text)


def run(tmp_path, steps, *args, shell=None):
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
    env = dict(os.environ, FAKE_GHPR_DIR=str(d), PATH=f"{bindir}:{os.environ['PATH']}")
    cmd = [WATCH, "7", "--interval", "0", *args]
    if shell:
        cmd = [shell, "-f", "-c", " ".join(cmd)]  # -f: no rc files, they reset PATH
    p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=30)
    p.polls = int((d / "count").read_text())
    p.ghpr_args = (d / "args").read_text().splitlines()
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
    assert lines[0]["pending"] == ["test"]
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
