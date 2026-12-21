# ghpr

One-call PR merge-safety read for agents. Collapses the "read every bot review + check
every gate before merging" dance into a single structured call: all reviews (with
bodies), every check run, mergeable state, and a computed **BLOCKED / READY** verdict
with reasons. Shells out to `gh` — zero auth code, reuses your existing login.

Third of a stateless trio — [`gitx`](https://github.com/evoleinik/gitx) writes (commit to
any branch/repo with no checkout), [`gitw`](https://github.com/evoleinik/gitw) orients
(where am I, in one read), and `ghpr` is the *pre-merge read*: the thing you run before
you trust a green check and merge.

## Install

    ln -sf ~/src/ghpr/ghpr ~/bin/ghpr   # needs `gh` (authed) + python3 on PATH

## Usage

    ghpr <number>                # human summary + verdict
    ghpr <number> --json         # bare JSON object (pipe to jq)
    ghpr <number> --repo owner/name
    ghpr --usage                 # {calls, ok, fail} from ~/.ghpr/usage.jsonl

## What it answers in one call

    { status, ready, number, title, state, url, mergeable, mergeStateStatus,
      reviewDecision, checks:{pass:[],fail:[],pending:[]}, check_counts,
      reviews:[{author,state,body}], comments:[{author,body}], blocking:[reasons] }

`status` ∈ ready · blocked · merged · closed. `blocking` lists exactly why an OPEN PR
can't merge (failing/pending checks, changes-requested, review-required, conflicts,
behind-base). Every bot review body is in `reviews` — so an agent can't merge without
having surfaced the review it was supposed to read.

Checks are **deduped to the latest run per name**, matching how GitHub itself decides.
`gh` returns every run posted against the head sha, so a check that failed and was then
re-run green appears twice; counting both invents a blocker on a PR GitHub already calls
CLEAN. Latest-wins cuts both ways — a green run does not immunize a later failure, and a
re-run still in flight outranks an older completed one.

Exit 0 on a successful read (the verdict is in the payload, not the exit code);
2 = gh not authed, 3 = PR not found, 4 = transient failure (network / rate limit / 5xx)
after retries.

**Exit 4 is the one a polling caller must handle.** A network blip is weather, not a
verdict: transient causes are retried twice with backoff, and only then reported — under
their own code so a loop can back off instead of mistaking silence for "no change". Auth
and not-found are never retried; they are facts about the world, not the connection.

## watch-pr: wait on a PR without writing a loop

    ln -sf ~/src/ghpr/watch-pr ~/bin/watch-pr   # needs ghpr + jq
    watch-pr <N> [--repo owner/name] [--interval 60] [--max-minutes 240] [--json]

Polls `ghpr <N> --json` and prints one line per poll. Start it after your push, in the
background. It exits when something needs you, and the last line says what:
0 merged, or all checks done and still open (with ghpr's `ready` and `blocking`);
1 a required check failed (named); 2 timeout; 3 closed; 4 three failed reads in a row;
5 the head changed (start it again); 64 usage error. Every failure prints `fix: ...` on
stderr. `--json` prints one JSON object per line, the last one with `exit` and `outcome`.

It reads ghpr's `checks.pending`, never the raw rollup, so a status that never resolves
(Vercel's team status with previews off) cannot keep it waiting. Zero checks right after
a push counts as waiting, for three polls.

A failed optional check does not end the watch, because the PR can still merge. It is named on
every poll line and on the last one. The list of required checks comes from the base branch's
protection. When it cannot be read, any failed check ends the watch.

### --until: wait for what the merge brings

    watch-pr 7 --until 'n=$(psql "$DB" -Atc "select count(*) from ...") && [ "$n" = 1 ]'
    watch-pr --until 'curl -s https://example.com/page | grep -q "new text"'
    watch-pr 7 --until true     # only the merge

Use it when you wait for a state after the merge: a deploy, a page, a column, a job row. It
watches the PR first, and a failed required check still ends it with exit 1. After the merge it runs
your command in bash at every poll until the command exits 0. Leave the number out when no PR
carries the change.

Your command answers with its exit code. 0 is reached. 1 with nothing on stderr is not yet.
Anything else is an error, and three in a row end the watch with exit 4. So a `2>` or `&>` in
the command is refused, because a hidden error looks like "not yet". Each run gets 120 seconds,
where the machine has `timeout`.

Two more reasons end it with exit 1. Something failed on the merge commit: a status, which is how
hosts such as Vercel report a deploy, or a GitHub Actions workflow started by the push. Or the PR is still open 10 polls after its checks finished.

## Test

    python3 -m pytest -q   # test_ghpr.py + test_watch_pr.py

<!-- AI agents: telemetry at ~/.ghpr/usage.jsonl (GHPR_HOME overrides).
     Run `ghpr <N> --json` before ANY merge. `.ready==false` → do not merge;
     read `.blocking` and every `.reviews[].body` first. Single Python file, stdlib, shells to gh. -->
