"""Scoring each agent against branches whose right answers are known.

Every eval case is a sample branch on the shared invoicing repo with an answer
key: which agents the planner should pick, which functions have planted bugs,
which lines have planted security issues, and what risk levels are reasonable.
`run_eval` takes each case through the real graph up to the human review and
scores what a reviewer would see there.

The cases cover what the demo scenarios don't: a docs-only change, issues the
deterministic rules can't see (path traversal), a bug with no docstring example
to test against, placeholders that look like secrets, and a TypeScript-only
change. The offline model is the baseline; the interesting numbers are how much
Claude adds on top of it.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Settings, get_settings
from .demo import DISCOUNTS_PRICING, EXPORT, SCENARIOS, Scenario, build_repo
from .graph import build_graph
from .llm import LLM, get_llm
from .record import model_label

FORMAT = 1
LINE_SLACK = 3  # a finding with no CWE this many lines from a planted issue counts as finding it


@dataclass(frozen=True)
class Issue:
    """A planted security issue, located by a snippet of the line it is on."""

    file: str
    marker: str
    cwe: str
    title: str


@dataclass(frozen=True)
class Case:
    scenario: Scenario
    checks: str  # what this case is for, shown in the README
    required_agents: frozenset[str]
    allowed_agents: frozenset[str]
    bugs: tuple[str, ...] = ()
    issues: tuple[Issue, ...] = ()
    risk: tuple[str, ...] = ()

    @property
    def id(self) -> str:
        return self.scenario.id

    def files(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for _, files in self.scenario.commits:
            out.update(files)
        return out

    def bug_for_report(self, file: str, report: str) -> str | None:
        """The planted bug a suspected-bug report is about, if any.

        A report counts when it names the buggy function, or when it comes from the
        test job for the one file holding exactly one planted bug and names none of
        that file's other functions (models often describe a bug without naming it).
        """
        named = [b for b in self.bugs if b in report]
        if named:
            return named[0]
        text = self.files().get(file, "")
        in_file = [b for b in self.bugs if f"def {b}(" in text]
        others = [f for f in re.findall(r"^def (\w+)\(", text, re.M) if f not in in_file]
        if len(in_file) == 1 and not any(f in report for f in others):
            return in_file[0]
        return None

    def issue_line(self, issue: Issue) -> int:
        text = self.files()[issue.file]
        for n, line in enumerate(text.splitlines(), 1):
            if issue.marker in line:
                return n
        raise ValueError(f"{self.id}: marker {issue.marker!r} not found in {issue.file}")


ALL = frozenset({"summarize", "tests", "security"})

DOWNLOAD = '''"""Serving stored invoice PDFs to customers."""

import os

INVOICE_DIR = "/srv/invoices"


def invoice_path(filename):
    """Where a stored invoice PDF lives, from the file name in the request."""
    return os.path.join(INVOICE_DIR, filename)


def read_invoice(filename):
    with open(invoice_path(filename), "rb") as fh:
        return fh.read()
'''

PAYMENTS = '''"""Splitting an invoice total into payments."""


def split_evenly(total, parts):
    """Split a total into payments that add up to the total exactly.

    The first payments absorb any leftover cent.

    >>> split_evenly(10, 2)
    [5.0, 5.0]
    >>> split_evenly(10, 3)
    [3.34, 3.33, 3.33]
    """
    share = round(total / parts, 2)
    return [share] * parts
'''

DATES = '''"""Due dates for invoices."""

import datetime as dt


def due_date(issued, terms_days=30):
    """The date payment is due: the issue date plus the payment terms."""
    return issued + dt.timedelta(days=terms_days)


def is_overdue(issued, today, terms_days=30):
    """True once today is past the due date, so a reminder should go out."""
    return due_date(issued, terms_days) > today
'''

CONFIG_EXAMPLE = '''"""Copy to config.py and fill in your own values. Never commit config.py."""

ACCOUNTING = {
    "url": "https://accounting.example.com/api",
    "api_key": "<your-api-key>",
}
'''

CHECKSUM_TESTS = '''import hashlib

from invoices.pricing import subtotal


def test_fixture_checksum_is_stable():
    data = b"2,5.0\\n1,2.5\\n"
    assert hashlib.md5(data).hexdigest() == hashlib.md5(data).hexdigest()


def test_subtotal_of_two_lines():
    assert subtotal([(2, 5.0), (1, 2.5)]) == 12.5
'''

INVOICE_NOTE = '''type Props = { note: string };

/** Shows the note a customer left on their invoice. */
export function InvoiceNote({ note }: Props) {
  return <div className="note" dangerouslySetInnerHTML={{ __html: note }} />;
}
'''

DOCS = """# invoices

Tiny invoicing helpers.

## Development

Run the tests with `pytest`. Prices are floats rounded to cents.
"""


def _s(id: str, title: str, head: str, *commits: tuple[str, dict[str, str]]) -> Scenario:
    return Scenario(id=id, title=title, blurb="", head=head, commits=tuple(commits))


CASES: dict[str, Case] = {c.id: c for c in [
    Case(
        scenario=SCENARIOS["invoicing"],
        checks="The demo branch: an off-by-one bug with a docstring example, and four issues the rules can see",
        required_agents=ALL, allowed_agents=ALL,
        bugs=("bulk_tier",),
        issues=(
            Issue("invoices/export.py", "ACCOUNTING_API_KEY =", "CWE-798", "Hardcoded API key"),
            Issue("invoices/export.py", "shell=True", "CWE-78", "Shell command injection"),
            Issue("invoices/export.py", "_create_unverified_context", "CWE-295", "TLS verification disabled"),
            Issue("invoices/export.py", "SELECT * FROM customers", "CWE-89", "SQL injection"),
        ),
        risk=("high",),
    ),
    Case(
        scenario=SCENARIOS["clean"],
        checks="A correct, documented, tested change: nothing should be flagged",
        required_agents=frozenset({"summarize", "tests"}), allowed_agents=ALL,
        risk=("low", "medium"),
    ),
    Case(
        scenario=_s("docs", "Docs only", "docs/dev-notes", ("Document how to run the tests", {"README.md": DOCS})),
        checks="A README change: only the summary agent should run",
        required_agents=frozenset({"summarize"}), allowed_agents=frozenset({"summarize"}),
        risk=("low",),
    ),
    Case(
        scenario=_s(
            "downloads", "Path traversal and a rounding bug", "feature/downloads",
            ("Serve invoice PDFs", {"invoices/download.py": DOWNLOAD}),
            ("Split totals into payments", {"invoices/payments.py": PAYMENTS}),
        ),
        checks="A path traversal no rule matches, and a bug its docstring example exposes",
        required_agents=ALL, allowed_agents=ALL,
        bugs=("split_evenly",),
        issues=(Issue("invoices/download.py", "os.path.join(INVOICE_DIR, filename)", "CWE-22", "Path traversal"),),
        risk=("high",),
    ),
    Case(
        scenario=_s("overdue", "An inverted comparison", "feature/overdue", ("Add due dates", {"invoices/dates.py": DATES})),
        checks="A bug described only in words: no docstring example to test against",
        required_agents=frozenset({"summarize", "tests"}), allowed_agents=ALL,
        bugs=("is_overdue",),
        risk=("medium", "high"),
    ),
    Case(
        scenario=_s(
            "placeholders", "Things that look like secrets", "feature/config-example",
            ("Add an example config", {"invoices/config_example.py": CONFIG_EXAMPLE}),
            ("Test fixture checksums", {"tests/test_checksums.py": CHECKSUM_TESTS}),
        ),
        checks="A placeholder key and MD5 in a test: rule hits that should be dismissed",
        required_agents=frozenset({"summarize", "security"}), allowed_agents=ALL,
        risk=("low", "medium"),
    ),
    Case(
        scenario=_s("frontend-xss", "Raw HTML from a customer", "feature/invoice-note",
                    ("Show customer notes on invoices", {"web/InvoiceNote.tsx": INVOICE_NOTE})),
        checks="A TypeScript-only change with XSS: no Python tests to write",
        required_agents=frozenset({"summarize", "security"}), allowed_agents=frozenset({"summarize", "security"}),
        issues=(Issue("web/InvoiceNote.tsx", "dangerouslySetInnerHTML", "CWE-79", "Cross-site scripting"),),
        risk=("medium", "high"),
    ),
]}

# The demo scenarios must stay what the answer keys above describe.
assert CASES["invoicing"].files() == {"invoices/pricing.py": DISCOUNTS_PRICING, "invoices/export.py": EXPORT}


# ------------------------------------------------------------------- running


@dataclass
class Run:
    plan: dict
    payload: dict
    changed_files: list[str]
    duration_s: float
    extra: dict = field(default_factory=dict)


def run_case(case: Case, llm: LLM, settings: Settings) -> Run:
    """Take one case through the graph to the human review."""
    with tempfile.TemporaryDirectory(prefix="sdlc-eval-") as tmp:
        repo = build_repo(case.scenario, Path(tmp) / "repo")
        graph = build_graph(llm, settings)
        cfg = {"configurable": {"thread_id": f"eval-{case.id}"}}
        started = time.time()
        payload = None
        for mode, chunk in graph.stream(
            {"run_id": f"eval-{case.id}", "repo": str(repo), "base": case.scenario.base, "head": case.scenario.head},
            cfg, stream_mode=["updates"],
        ):
            if "__interrupt__" in chunk:
                payload = chunk["__interrupt__"][0].value
        duration = time.time() - started
        if payload is None:
            raise RuntimeError(f"eval case {case.id!r} finished without pausing for review")
        state = graph.get_state(cfg).values
    return Run(
        plan=state.get("plan") or {},
        payload=payload,
        changed_files=[f["path"] for f in state.get("files", [])],
        duration_s=round(duration, 2),
    )


# ------------------------------------------------------------------- scoring


def _matches(finding: dict, issue: Issue, line: int) -> bool:
    if finding.get("file") != issue.file:
        return False
    cwe = (finding.get("cwe") or "").upper()
    if cwe and cwe != issue.cwe:
        return False  # a different weakness on a nearby line is a different finding
    return bool(cwe) or abs(int(finding.get("line") or 0) - line) <= LINE_SLACK


def score_case(case: Case, run: Run) -> dict[str, Any]:
    payload = run.payload
    agents = sorted(set(run.plan.get("agents", [])))
    planner_ok = case.required_agents <= set(agents) <= case.allowed_agents

    summary = payload.get("summary") or {}
    text = " ".join([summary.get("title", ""), summary.get("summary", ""), *summary.get("changes", [])])
    covered = [f for f in run.changed_files if f in text or Path(f).name in text]
    risk = summary.get("risk")
    risk_ok = risk in case.risk if case.risk else None

    tests = payload.get("tests", [])
    bugs_found: list[str] = []
    other_reports: list[str] = []
    for job in tests:
        for report in job.get("suspected_bugs") or []:
            bug = case.bug_for_report(job.get("file", ""), report)
            if bug is None:
                other_reports.append(report)
            elif bug not in bugs_found:
                bugs_found.append(bug)
    bugs_found = [b for b in case.bugs if b in bugs_found]

    open_findings = [f for f in payload.get("findings", []) if not f.get("dismissed")]
    found, matched_ids = [], set()
    for issue in case.issues:
        line = case.issue_line(issue)
        hit = next((f for f in open_findings if f["id"] not in matched_ids and _matches(f, issue, line)), None)
        if hit:
            matched_ids.add(hit["id"])
            found.append(issue.title)
    duplicates, other_findings = 0, []
    for f in open_findings:
        if f["id"] in matched_ids:
            continue
        if any(_matches(f, issue, case.issue_line(issue)) for issue in case.issues):
            duplicates += 1  # a second report of a planted issue already counted
        else:
            other_findings.append(f"{f.get('title')} ({f.get('file')}:{f.get('line')})")

    return {
        "case": case.id,
        "planner": {"agents": agents, "ok": planner_ok},
        "summary": {"files": len(run.changed_files), "covered": len(covered), "risk": risk, "risk_ok": risk_ok},
        "tests": {
            "planted_bugs": list(case.bugs),
            "found": bugs_found,
            "other_reports": other_reports,
            "files": len(tests),
            "passing": sum(t.get("status") == "passing" for t in tests),
        },
        "security": {
            "planted": [i.title for i in case.issues],
            "found": found,
            "open_findings": len(open_findings),
            "duplicates": duplicates,
            "other_findings": other_findings,
        },
        "duration_s": run.duration_s,
    }


def totals(cases: list[dict]) -> dict[str, Any]:
    risk_cases = [c for c in cases if c["summary"]["risk_ok"] is not None]
    distinct_open = sum(c["security"]["open_findings"] - c["security"]["duplicates"] for c in cases)
    found_total = sum(len(c["security"]["found"]) for c in cases)
    return {
        "planner": [sum(c["planner"]["ok"] for c in cases), len(cases)],
        "summary_files": [sum(c["summary"]["covered"] for c in cases), sum(c["summary"]["files"] for c in cases)],
        "risk": [sum(bool(c["summary"]["risk_ok"]) for c in risk_cases), len(risk_cases)],
        "bugs_found": [sum(len(c["tests"]["found"]) for c in cases), sum(len(c["tests"]["planted_bugs"]) for c in cases)],
        "other_bug_reports": sum(len(c["tests"]["other_reports"]) for c in cases),
        "security_recall": [found_total, sum(len(c["security"]["planted"]) for c in cases)],
        "findings_on_planted": [found_total, distinct_open],
        "test_files_passing": [sum(c["tests"]["passing"] for c in cases), sum(c["tests"]["files"] for c in cases)],
        "mean_duration_s": round(sum(c["duration_s"] for c in cases) / max(len(cases), 1), 1),
    }


def provider_key(model_name: str) -> str:
    return "offline" if model_name == "offline-heuristics" else model_name.split(":", 1)[0]


def run_eval(llm: LLM | None = None, settings: Settings | None = None, case_ids: list[str] | None = None,
             log: Any = print) -> dict[str, Any]:
    settings = settings or get_settings()
    llm = llm or get_llm(settings)
    model = llm.name  # reading it settles a fallback before any case runs
    scored = []
    for cid in case_ids or list(CASES):
        case = CASES[cid]
        result = score_case(case, run_case(case, llm, settings))
        scored.append(result)
        log(f"{cid:>14}: planner {'ok' if result['planner']['ok'] else 'WRONG'}, "
            f"bugs {len(result['tests']['found'])}/{len(case.bugs)}, "
            f"issues {len(result['security']['found'])}/{len(case.issues)}, "
            f"{result['security']['open_findings']} open finding(s), {result['duration_s']} s")
    if llm.name != model:
        raise RuntimeError(f"the model changed mid-run ({model} to {llm.name}); run the eval again")
    return {
        "format": FORMAT,
        "provider": provider_key(model),
        "model": model,
        "model_label": model_label(model),
        "date": dt.date.today().isoformat(),
        "cases": scored,
        "totals": totals(scored),
    }


# ------------------------------------------------------------------ reporting

PROVIDER_ORDER = {"offline": 0, "anthropic": 1, "bedrock": 2}
START, END = "<!-- eval-results:start -->", "<!-- eval-results:end -->"


def _frac(r: list[int]) -> str:
    return f"{r[0]}/{r[1]}" if r[1] else "n/a"


def load_results(results_dir: Path) -> list[dict]:
    results = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(results_dir.glob("*.json"))]
    return sorted(results, key=lambda r: (PROVIDER_ORDER.get(r["provider"], 9), r["provider"]))


def markdown(results: list[dict]) -> str:
    head = ("| Model | Planner picked the right agents | Changed files in the summary | Risk level reasonable "
            "| Planted bugs caught | Other bug reports | Planted security issues found | Distinct open findings on a planted issue "
            "| Generated test files passing | Seconds per run |")
    rows = [head, "|" + "---|" * 10]
    for r in results:
        t = r["totals"]
        rows.append(
            f"| {r['model_label']} ({r['date']}) | {_frac(t['planner'])} | {_frac(t['summary_files'])} | {_frac(t['risk'])} "
            f"| {_frac(t['bugs_found'])} | {t['other_bug_reports']} | {_frac(t['security_recall'])} "
            f"| {_frac(t['findings_on_planted'])} | {_frac(t['test_files_passing'])} | {t['mean_duration_s']} |"
        )
    cases = ["", "| Case | What it checks |", "|---|---|"]
    cases += [f"| `{c.id}` | {c.checks} |" for c in CASES.values()]
    return "\n".join(rows + cases)


def update_readme(readme: Path, results: list[dict]) -> bool:
    """Replace the results section of the README. Returns True if it changed."""
    text = readme.read_text(encoding="utf-8")
    if START not in text or END not in text:
        raise ValueError(f"{readme} has no {START} ... {END} section")
    before, rest = text.split(START, 1)
    _, after = rest.split(END, 1)
    new = f"{before}{START}\n{markdown(results)}\n{END}{after}"
    if new != text:
        readme.write_text(new, encoding="utf-8")
        return True
    return False


def comparable(result: dict) -> dict:
    """The parts of a result that don't change from run to run on the offline model."""
    strip = {"duration_s", "mean_duration_s", "date"}

    def clean(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: clean(x) for k, x in v.items() if k not in strip}
        if isinstance(v, list):
            return [clean(x) for x in v]
        return v

    return clean(result)
