# FirstPass

PR prep before the human review: agents draft the description, tests and security findings, and you approve. (Formerly AI-Native SDLC Orchestrator; the repo, package and `sdlc-orchestrator` command keep that name.)

An agentic workflow that prepares pull requests. A planner agent reads a branch's diff and sends work to three specialist agents, which write the PR description, generate and run unit tests, and scan the change for security issues. Each agent works in a plan, observe, execute loop, streams its reasoning to a live dashboard over WebSocket, and then the whole run pauses until a human approves, edits or rejects it.

Built with **LangGraph**, **Claude** (Claude API or AWS Bedrock), **FastAPI**, and **React + TypeScript**.

**Try it:** [gilbertanderson.com/firstpass](https://gilbertanderson.com/firstpass/) replays recorded runs of the real agents in your browser. Watch them work through a branch, then approve, edit or reject the PR yourself and download what they prepared. Nothing is installed and nothing leaves the page.

![The browser demo paused for review: agent lanes for the planner, PR summary, test generation and security scan](docs/demo.png)

## How it works

```
observe_diff -> plan --+--> summarize ------------------------------+
                       +--> tests_plan -> tests_write -> tests_run -+--> human_review -> finalize
                       |                      ^             |       |     (interrupt)
                       |                      +--- retry ---+       |
                       +--> security_rules -> security_review ------+
```

| Agent | Plan | Observe | Execute |
|---|---|---|---|
| **Planner** | Decides which agents the diff needs and what each should focus on | Parses the diff, commit messages and changed symbols | Fans out to the chosen agents in parallel |
| **PR summary** | | Reads the diff and commits | Writes the title, description, risk level, testing notes and reviewer checklist |
| **Test generation** | Finds the top-level Python functions the diff touched | Runs the tests with pytest against a clean checkout of the PR head | Writes a test file; on failure, reads the pytest output and rewrites it, up to 3 attempts. If a failure points at a bug in the code rather than the test, it keeps the test as `xfail` and reports the suspected bug |
| **Security scan** | | Runs 12 deterministic rules (secrets, shell and SQL injection, unsafe deserialization, disabled TLS checks and more) over added lines | The model confirms or dismisses each hit in context and looks for issues the rules can't catch |

`human_review` is a deferred node, so it waits for every branch, including the test retry loop, and then calls LangGraph's `interrupt`. The reviewer can edit the title, dismiss false positives, keep or drop the generated tests, optionally write them into the repo, and add a note. Nothing is written until they approve. Open critical or high findings raise the PR's risk to high.

On approval the run writes `PR_DESCRIPTION.md`, the passing test files and `security-report.json` to `runs/<run-id>/`.

## Quick start

```bash
# backend
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# dashboard
cd ../frontend && npm install && npm run build

# serve the API and the built dashboard on http://127.0.0.1:8000
cd ../backend && sdlc-orchestrator serve
```

Click **Run the demo**. It creates a small invoicing repo whose feature branch has a real off-by-one bug (`bulk_tier(50)` returns 5 instead of the documented 10) and a file with a hardcoded API key, a `shell=True` call, string-built SQL and disabled TLS verification. You'll see the test agent fail, retry and flag the bug, and the security agent report the four issues. A second sample, `clean`, is a tidy change with tests by its author, which passes on the first try.

For frontend development, run `npm run dev` in `frontend/` while the backend is running; Vite proxies `/api` and `/ws` to port 8000.

### Command line

```bash
sdlc-orchestrator run --repo ~/code/my-service --base main --head my-branch   # review in the terminal
sdlc-orchestrator run --demo --yes --json                                     # sample repo, auto-approve
sdlc-orchestrator run --demo --scenario clean --yes                           # the clean sample
sdlc-orchestrator demo-repo ./sample                                          # create the sample repo
sdlc-orchestrator record --out-dir ../frontend/public/runs                    # record runs for the browser demo
```

## Browser demo

The demo at gilbertanderson.com runs without a server, because the server runs model-written tests and shouldn't be exposed to the internet. Instead it replays real runs:

1. `sdlc-orchestrator record` runs each sample through the real graph up to the human review, and saves every message the server would have sent over the WebSocket, with its timing, plus the diff and the agent's own summary (`frontend/public/runs/`).
2. The dashboard builds a second time with `npm run build:demo`. The only difference is where messages come from: a `ReplayTransport` plays a recording into the same reducer and components the live dashboard uses, at reading pace, with pause, 4x and skip.
3. When a visitor approves or rejects, `frontend/src/demo/outputs.ts` builds the PR description, test files and security report in the browser. It's a TypeScript port of `prepare_outputs`, and its tests compare it byte for byte with golden outputs that Python writes for the same recordings, so the two can't drift apart.

![After approval: the files to download and a preview of the PR description, with the dismissed finding left out](docs/demo-report.png)

On every push to `main`, the Pages workflow re-records the offline runs from that commit's code, checks the port against them, runs the browser tests (desktop, phone and an axe accessibility scan) and deploys. Runs recorded with Claude (`LLM_PROVIDER=anthropic` or `bedrock`, then `sdlc-orchestrator record --scenario invoicing ...`) are committed and deployed as they are. Each provider gets its own recording, so a Claude API run and a Bedrock run can be in the demo at the same time.

### Recording with Claude from GitHub Actions

The **Record a Claude run** workflow records the invoicing sample with Claude and opens a PR with the result. Its `providers` input defaults to `both`, which records with each provider in parallel and opens one PR with whichever runs succeeded.

**Claude API (`anthropic`).** Create a key at console.anthropic.com and save it as the repository secret `ANTHROPIC_API_KEY` (Settings, Secrets and variables, Actions). Then run the workflow.

**Amazon Bedrock (`bedrock`).** Uses GitHub's OIDC token instead of stored AWS keys. One-time setup:

1. In the Amazon Bedrock console (us-east-1), open Claude Sonnet 5.5 in the model catalog and submit Anthropic's use case form.
2. In AWS CloudShell, create the role that only this repo's `main` branch can assume. Rerunning it later updates the role:

   ```bash
   curl -sO https://raw.githubusercontent.com/gilbertanderson/firstpass/main/infra/setup-bedrock-role.sh && bash setup-bedrock-role.sh
   ```

3. Run the workflow from the Actions tab with `providers` set to `both` or `bedrock`. With the `ANTHROPIC_API_KEY` secret set, a Bedrock job falls back to the Claude API if Bedrock fails, and its result is labelled with the model that actually ran. It assumes the role named in the `AWS_ROLE_ARN` repo variable (Settings, then Secrets and variables, then Actions), which is the ARN the setup script prints. To run a different Claude model on Bedrock, set a `BEDROCK_MODEL_ID` variable there too (for example `us.anthropic.claude-sonnet-4-6` while a new account waits on access to the newest models).

**Switching from the Claude API to Bedrock.** Nothing in the code changes. Once a test prompt answers in the Bedrock playground for Claude Sonnet 5.5, run the workflow again (`both` is fine) and merge its PR. The Bedrock run then sits next to the Claude API run. To show only Bedrock, delete `invoicing-anthropic.json` and its entry in `frontend/public/runs/index.json`, then remove the `ANTHROPIC_API_KEY` secret.

```bash
cd frontend
npm run dev:demo          # the demo with hot reload, at /firstpass/
npm run build:demo        # static build in dist-demo/
npm run e2e               # Playwright: the full visitor flow on desktop and phone
```

## Models

| `LLM_PROVIDER` | What runs |
|---|---|
| `offline` (default) | A deterministic heuristic model that answers every agent task without any credentials. It builds tests from docstring examples and signatures, confirms rule hits and dismisses obvious placeholders. It's what the tests and the demo use. |
| `anthropic` | Claude through the Claude API. Reads `ANTHROPIC_API_KEY`; `ANTHROPIC_MODEL` defaults to `claude-sonnet-5-5`. |
| `bedrock` | Claude on AWS Bedrock through the Converse API (`langchain-aws`). Uses your normal AWS credentials. |
| `openai` | GPT through the OpenAI Responses API. Reads `OPENAI_API_KEY`; `OPENAI_MODEL` defaults to `gpt-6.2-sol`. |
| `xai` | Grok through the xAI Responses API. Reads `XAI_API_KEY`; `XAI_MODEL` defaults to `grok-4.7`. |
| `google` | Gemini through Google's OpenAI-compatible endpoint. Reads `GEMINI_API_KEY` (or `GOOGLE_API_KEY`); `GEMINI_MODEL` defaults to `gemini-3.8-flash`. |

Set `LLM_FALLBACK` to a second provider to keep runs going when the first one is down. For example, `LLM_PROVIDER=bedrock LLM_FALLBACK=anthropic` sends a tiny test prompt to Bedrock when a run starts and uses the Claude API instead if it fails, and also switches over for the rest of the run if Bedrock errors partway through.

```bash
export LLM_PROVIDER=bedrock
export AWS_REGION=us-east-1
export BEDROCK_MODEL_ID=us.anthropic.claude-sonnet-5-5            # any Bedrock chat model ID or inference profile
```

Other settings: `MAX_TEST_ATTEMPTS` (3), `MAX_TEST_FILES` (3), `TEST_TIMEOUT_S` (60), `RUNS_DIR` (`./runs`).

Each run also has a model-use limit so a retry loop or a huge diff can't run up a bill: `MAX_MODEL_CALLS` (40 calls) and `MAX_INPUT_CHARS` (400,000 characters of prompts). A normal demo run uses fewer than 10 calls. A run that hits a limit stops with a message saying so, and can be retried. Set either to 0 to turn it off.

`sdlc-orchestrator check` sends a one-line prompt to every provider that has a key set and prints which work, so a dead key or an empty account shows up before a run needs it. The **Check model providers** workflow does the same with the keys saved as repository secrets, and only runs when you start it.

### Changing the model or key from the dashboard

When a key expires, an account runs out of credit or Bedrock access is turned off, the run stops with a panel that says which provider failed and why (bad key, no credit, no access, unknown model ID, rate limited, unreachable) and what to do about it. Pick a provider, change the model ID or paste a new key, and FirstPass sends a one-line test prompt before switching, so a bad choice is reported in the form instead of failing the next run. If the test passes, the failed run starts again on the new model. The same form is behind **Change model or API key** in the sidebar, and it opens on its own if the configured provider can't start (for example, `LLM_PROVIDER=xai` with no key), because the server now starts anyway.

A pasted key is sent once to the FirstPass server on your machine, kept in memory until the server stops, and used only to call that provider. It is never written to disk, never sent back to the browser and stripped from error messages. To keep a key across restarts, set its environment variable instead. Changing the model is refused unless the request comes from this machine (and carries no proxy headers), is addressed to `localhost`, and comes from FirstPass's own page or the Vite dev server, so other websites can't post to it. It's also refused while a run is running, so one run never mixes models.

## Evaluation

FirstPass is scored on sample branches whose right answers are known: which agents the planner should pick, which functions have planted bugs, and which lines have planted security issues. Each case runs through the real graph up to the human review, and the scorer checks what a reviewer would see there. A finding counts for a planted issue when it's in the right file and names the issue's CWE, or names no CWE and is within 3 lines of it; a second finding for an issue already counted is a duplicate. A suspected bug counts when it names the buggy function, or comes from the test job for the file holding that one planted bug without naming another function there. Findings and bug reports that match nothing planted are listed as other, not false: many are real issues the cases didn't plant.

<!-- eval-results:start -->
| Model | Planner picked the right agents | Changed files in the summary | Risk level reasonable | Planted bugs caught | Other bug reports | Planted security issues found | Distinct open findings on a planted issue | Generated test files passing | Seconds per run |
|---|---|---|---|---|---|---|---|---|---|
| Offline heuristic model (2026-12-03) | 7/7 | 12/12 | 7/7 | 2/3 | 0 | 5/6 | 5/5 | 6/6 | 1.1 |

| Case | What it checks |
|---|---|
| `invoicing` | The demo branch: an off-by-one bug with a docstring example, and four issues the rules can see |
| `clean` | A correct, documented, tested change: nothing should be flagged |
| `docs` | A README change: only the summary agent should run |
| `downloads` | A path traversal no rule matches, and a bug its docstring example exposes |
| `overdue` | A bug described only in words: no docstring example to test against |
| `placeholders` | A placeholder key and MD5 in a test: rule hits that should be dismissed |
| `frontend-xss` | A TypeScript-only change with XSS: no Python tests to write |
<!-- eval-results:end -->

The offline model is the baseline. It only finds what the 12 rules match and what docstring examples prove, so it misses the path traversal and the bug described only in words. Claude's rows show what the model adds on top.

```bash
cd backend
sdlc-orchestrator eval --out-dir ../evals/results                      # offline baseline
LLM_PROVIDER=anthropic sdlc-orchestrator eval --out-dir ../evals/results  # or bedrock
sdlc-orchestrator eval-report --results-dir ../evals/results --readme ../README.md
```

The **Evaluate with Claude** workflow does the same from GitHub Actions for the Claude API, Bedrock or both, and opens a PR with the new rows. CI re-runs the offline eval on every push and fails if its scores or this table drift from what's committed. Per-case details are in `evals/results/`.

## API

| Method | Path | |
|---|---|---|
| `GET` | `/api/health` | Version and active model |
| `GET` | `/api/model` | Active model, where it came from, any setup problem, and every provider with its default model and whether a key is set (never the key) |
| `POST` | `/api/model` | `{"provider": "xai", "model": "grok-4.7", "api_key": "..."}`. Tests the choice with a tiny prompt, then switches. Local requests only |
| `POST` | `/api/runs/{id}/retry` | Start a failed run again with the current model |
| `POST` | `/api/runs` | Start a run: `{"repo": "/path", "base": "main", "head": "HEAD"}`, `{"diff": "..."}` or `{"demo": true}` (add `"scenario": "clean"` for the clean sample) |
| `GET` | `/api/runs`, `/api/runs/{id}` | List runs, or get a run's events, review payload and report |
| `POST` | `/api/runs/{id}/review` | `{"decision": "approve" \| "reject", "title", "note", "dismissed": [ids], "include_tests", "apply_tests"}` |
| `WS` | `/ws/runs/{id}` | Sends a snapshot, then `event` and `status` messages. Send `{"type": "review", "review": {...}}` to resume |

## Security note

The test agent runs model-written code with your Python interpreter, in a temporary checkout with a timeout. The server binds to `127.0.0.1` by default; don't expose it on a network you don't trust. Keys pasted into the dashboard stay in the server's memory and are only accepted from this machine (see above).

## Tests

```bash
cd backend && pytest -q      # diff parsing, rules, offline model, full graph runs, recordings, the offline eval, HTTP and WebSocket API
cd frontend && npm test      # reducer, agent lanes, review panel, replay player, output parity with Python
cd frontend && npm run e2e   # the browser demo end to end, with an accessibility scan
```

## Project layout

```
backend/sdlc_orchestrator/
  graph.py           LangGraph workflow and agents
  llm.py             Claude API, Bedrock and offline models
  prompts.py         Agent system prompts
  security_rules.py  Deterministic security rules
  testrunner.py      Clean checkouts and pytest runs
  diff.py            Diff parsing and git helpers
  report.py          PR description rendering
  server.py          FastAPI + WebSocket server
  cli.py             Command line
  demo.py            Sample repositories
  record.py          Recording runs for the browser demo
  evals.py           Eval cases with answer keys, scoring and the README table
frontend/src/        React dashboard
frontend/src/demo/   Browser demo: replay player, output port, diff view, downloads
frontend/public/runs Recorded runs the demo replays
evals/results/       Eval scores per model provider
```

## Status

In active development, with a public browser demo of recorded runs. Next up: eval rows for Claude on the Claude API and Bedrock, posting the description and findings straight to a GitHub pull request, test generation for TypeScript with Vitest, and persisting runs across server restarts.

## License

MIT. See [LICENSE](LICENSE).
