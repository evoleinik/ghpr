# ghpr — for AI agents

Run `ghpr <N> --json` BEFORE merging any PR. It returns every bot review body + every
check state + a merge verdict in one call, so "green check but a review said no" and
"forgot to read the claude[bot] review" become structurally impossible.

- `.ready == false` → DO NOT MERGE. Read `.blocking` (the exact reasons) and every
  `.reviews[].body` (the bot verdicts) before doing anything else.
- `.status` ∈ `ready` · `blocked` · `merged` · `closed`.
- `.checks.fail` / `.checks.pending` name the specific gates; `.reviewDecision` is the
  required-review state.
- Exit 3 = PR not found, 2 = gh not authed, 4 = transient (network/rate-limit/5xx) after
  2 retries with backoff — a poller must back off and retry, never read it as a verdict.
- A pending `Vercel Deployments – <team>` status is ignored. With previews off it never resolves. A failed one still blocks.

Read-only. To open/merge a PR use `gitx pr`; to know which branch you're on use `gitw`.
`ghpr` is the gate you read before you trust a merge.

To wait on a PR, run `watch-pr <N>` in the background (Bash `run_in_background`) right after
the push. Never write your own `gh pr view` loop. Exit 0 merged or checks done, 1 failed required check (an optional one is only named),
2 timeout, 3 closed, 4 reads failing, 5 head changed (run it again).

To wait for something after the merge (a deploy, a page, a column), add
`--until '<command>'`. The command exits 0 for reached and 1 for not yet, and must leave its
stderr visible. Leave `<N>` out when no PR carries the change.
`--until true` waits for the merge alone. Tests: `python3 -m pytest -q`.
