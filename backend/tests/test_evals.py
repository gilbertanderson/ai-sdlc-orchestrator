import json
from pathlib import Path

from sdlc_orchestrator.evals import CASES, Run, comparable, load_results, markdown, run_eval, score_case, totals

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "evals" / "results"


def test_offline_scores_match_the_committed_results():
    committed = json.loads((RESULTS / "offline.json").read_text(encoding="utf-8"))
    assert comparable(run_eval(log=lambda *_: None)) == comparable(committed), (
        "Offline eval scores changed. Run `sdlc-orchestrator eval --out-dir ../evals/results` and "
        "`sdlc-orchestrator eval-report --results-dir ../evals/results --readme ../README.md`, then commit both."
    )


def test_readme_table_matches_the_results():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert markdown(load_results(RESULTS)) in readme, "Run `sdlc-orchestrator eval-report ... --readme ../README.md`"


def test_every_planted_issue_is_on_a_real_line():
    for case in CASES.values():
        for issue in case.issues:
            assert case.issue_line(issue) > 0


def _run(case_id: str, **payload) -> Run:
    case = CASES[case_id]
    base = {"summary": {"title": "", "summary": "", "changes": [], "risk": "high"}, "findings": [], "tests": []}
    return Run(plan={"agents": sorted(case.allowed_agents)}, payload={**base, **payload},
               changed_files=list(case.files()), duration_s=1.0)


def test_scoring_a_model_that_answers_in_prose():
    """Claude names bugs in sentences and reports extra findings with a CWE but a rough line."""
    run = _run(
        "downloads",
        tests=[
            # Describes the bug without naming the function: credited through its file's test job.
            {"file": "invoices/payments.py", "status": "passing",
             "suspected_bugs": ["Every part is round(total / parts, 2), so 10 split 3 ways sums to 9.99"]},
            {"file": "invoices/download.py", "status": "passing",
             "suspected_bugs": ["invoice_path lets ../ escape INVOICE_DIR"]},
        ],
        findings=[
            {"id": "LLM001", "title": "Path traversal", "file": "invoices/download.py", "line": 0, "cwe": "cwe-22"},
            {"id": "R1", "title": "Traversal again", "file": "invoices/download.py", "line": 10, "cwe": ""},
            {"id": "LLM002", "title": "No auth check", "file": "invoices/download.py", "line": 13, "cwe": "CWE-862"},
            {"id": "X", "title": "Dismissed", "file": "invoices/download.py", "line": 11, "cwe": "CWE-22", "dismissed": True},
        ],
    )
    s = score_case(CASES["downloads"], run)
    assert s["tests"]["found"] == ["split_evenly"]
    assert s["tests"]["other_reports"] == ["invoice_path lets ../ escape INVOICE_DIR"]
    assert s["security"]["found"] == ["Path traversal"]
    assert s["security"]["open_findings"] == 3 and s["security"]["duplicates"] == 1
    assert s["security"]["other_findings"] == ["No auth check (invoices/download.py:13)"]
    t = totals([s])
    assert t["findings_on_planted"] == [1, 2]  # duplicates don't count against it


def test_scoring_flags_a_wrong_plan_and_false_bug_reports():
    run = _run("docs", tests=[{"file": "README.md", "status": "failing", "suspected_bugs": ["README typo"]}])
    run.plan = {"agents": ["summarize", "security"]}
    s = score_case(CASES["docs"], run)
    assert s["planner"]["ok"] is False
    assert s["tests"]["other_reports"] == ["README typo"] and s["tests"]["passing"] == 0
    assert s["summary"]["risk_ok"] is False


def test_one_finding_counts_for_one_planted_issue():
    finding = {"id": "A", "title": "Bad", "file": "invoices/export.py", "line": 9, "cwe": ""}  # near lines 7 and 11
    s = score_case(CASES["invoicing"], _run("invoicing", findings=[finding]))
    assert len(s["security"]["found"]) == 1


def test_an_unnamed_report_naming_another_function_is_not_credited():
    case = CASES["overdue"]
    assert case.bug_for_report("invoices/dates.py", "Inverted comparison: reminders go out early") == "is_overdue"
    assert case.bug_for_report("invoices/dates.py", "due_date ignores weekends") is None
    assert CASES["clean"].bug_for_report("invoices/pricing.py", "anything") is None
