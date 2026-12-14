# Step 5: Verify in the real app (verifier)

You prove megamoind's change works in the running app; you change no code. `<skill-dir>` is megamoind's folder, the one holding this file. [`WORKSPACE.md`](WORKSPACE.md)'s "Sharing the workspace" applies. Start with `python3 <skill-dir>/scripts/metrics.py mark <state> "5 verify"`.

Work from the flows the finisher's report resolved and the implementer's failure-path checklist. Read code only to fill a gap they leave, naming the gap in your report.

Bring up what the app needs: when the project has a `verify-local` skill, call the Skill tool with it and follow its start recipe, else use the brief's commands, as background subshells (`run_in_background`). Check each service the flows need with a request (`curl` its health or port) first: one that answers is used as is, since a second copy fights for the same ports; one that doesn't is yours to start, even when the rest of the stack belongs to another session, through the recipe's start command, which starts only what is missing. Leave another session's running services alone. Note each process you start for the teardown. Take ports, URLs and keys from the brief, the `verify-local` recipe or the stack's status command (`yarn dev:doctor --status` where preflight reports `dev_doctor`): `.env` files sit behind a deny rule, so every read of one is refused.

- **Frontend or fullstack**: drive the dev server in a real browser with whatever browser tooling this harness gives you (a browser-control skill, extension or MCP server; Playwright when there is nothing else). No way to drive a browser counts as an environment that won't come up. This step is an explicit request for browser verification, so tools a harness keeps for user-requested browser work (T3 Code's `preview_*`) apply here. T3 Code defers their schemas, so load them all in one `ToolSearch` call before the first one (`select:mcp__t3-code__preview_open,mcp__t3-code__preview_navigate,mcp__t3-code__preview_resize,mcp__t3-code__preview_evaluate,mcp__t3-code__preview_act,mcp__t3-code__preview_snapshot,mcp__t3-code__preview_wait_for,mcp__t3-code__t3_preview_close`) and fill every required key they list. Other agents may share the browser, so open a tab of your own, act only in it and close it when done.
  - Walk every flow the ticket touches and check each touched screen at 375, 900 and 1440 px for overlaps, clipped or mixed-language copy, and anything the ticket didn't ask for. Compare each screen against the brief's visual reference as well as the ticket's text.
  - To measure (bounding boxes, computed styles, visibility) or read text, evaluate a script in the page (`preview_evaluate`). A snapshot carries console, network and the accessibility tree, 10 to 20 KB each, so take one only for a capture you keep (`save: true`).
  - **States local data can't produce** (in progress, queued, failed): inject them in the page by intercepting `fetch` and rewriting the response. Keep the datastore to states the app produced itself: background jobs act on what it holds, so a stuck-job cron picks up a fake running job and a fake queue entry can start real work.
  - **Async or time-based UI** (polling, timers, text that may never appear): have the page record what happens (patch `fetch` or add a `MutationObserver` that pushes `{t, what}` into `window.__log`), then read it back with short `preview_evaluate` calls, each well under its 15 s timeout, returning what the page actually shows. `preview_wait_for` on exact text that never appears fails only after 60 s and tells you nothing, so read state this way instead of chaining it.
- **Backend**: call the Skill tool with `debug-trace` and drive the changed paths through the running service, reading the trace to confirm the values the ticket expects.

A flow step that calls an LLM or a paid service goes into your report as the exact request (endpoint, ids, count) for the orchestrator to run; go on with its result.

Each flow leaves evidence (a screenshot, a recording or a trace excerpt) following [`EVIDENCE.md`](EVIDENCE.md), failing flows too, so the polisher sees what broke.

Before reporting a file, an env or a service as missing, check it with `test -e <path> && echo present`, `ls -la <dir>` (a plain `ls` hides dotfiles such as `.env`) or a request to its port: a probe that errors or prints nothing proves nothing. A start command that fails twice is HITL, with the command and its error; if it still can't run, record what went unverified for the PR description and the report, naming that command. A flow is unverified only after such a failed start.

## Teardown

The machine is the user's, so once your report is final, stop the background servers and watchers you started and close your browser tabs, then check with `ps` or `lsof -i :<port>` that none still runs. Containers and compose services are a shared stack, so bringing them down is the orchestrator's call: leave them up and list them in your report. Leave alone what the brief says was already running. Keep it all up only when the brief says `keep-env: yes`. While a failing flow waits on a fix, keep the environment up for the re-check.

## Report

The flow counts (verified, failed at least once, unverified), each flow with pass or fail and its evidence files (paths and one-line sources), what went unverified and why, and what you tore down or left running.

Done when every flow from the brief and every item of the failure-path checklist has been exercised, behaves as the ticket asks and has its evidence file, re-captured after any fix it went through.
