"""
The orchestration flow — exactly the pipeline described:

    code file  ──parse──▶  CodeGraph
                                    ╲
    requirement ─big LLM fills JSON▶ Intent ──▶ overlap ──▶ divergences
                                                                │
                          big LLM breaks divergences into tasks │
                                                                ▼
                                     small LLM writes a fix per task

`run_flow` returns everything each stage produced so a caller (or a test) can
inspect the graph, the overlap report, the planned tasks and the generated
fixes. The LLM stages are injected, so the same function runs with MockLLM for
tests and with your local models in anger.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

from .cpg import build_cpg
from .intent import Intent, load_intent
from .overlap import overlap, Report, Finding
from .llm import BigModel, SmallModel, FixTask, make_clients


@dataclass
class FlowResult:
    code_graph: "Any"
    report: Report
    tasks: List[FixTask] = field(default_factory=list)
    fixes: List[str] = field(default_factory=list)

    @property
    def divergences(self) -> List[Finding]:
        return self.report.divergences

    @property
    def unresolved_by_static(self) -> List[Finding]:
        """Findings the overlap could NOT settle — the honest hand-off to the
        runtime test. These are not fixed here; they are flagged for execution."""
        from .overlap import UNCHECKABLE
        return [f for f in self.report.findings if f.verdict == UNCHECKABLE]


def run_flow(source: str, intent: "Intent | dict | str",
             big: Optional[BigModel] = None,
             small: Optional[SmallModel] = None) -> FlowResult:
    """Run the whole pipeline once. `intent` may be an Intent, a dict, a JSON
    string, or a path. If big/small are omitted, a MockLLM drives both roles."""
    intent = load_intent(intent) if not isinstance(intent, Intent) else intent
    if big is None or small is None:
        mock_big, mock_small = make_clients("mock")
        big = big or mock_big
        small = small or mock_small

    # For testing, we just use the python frontend directly
    graph = build_cpg(source)
    report = overlap(intent, graph.flatten())

    divergences = report.divergences
    tasks = big.plan_fixes(divergences, intent) if divergences else []
    fixes = [small.write_fix(t, source) for t in tasks]

    return FlowResult(code_graph=graph, report=report, tasks=tasks, fixes=fixes)
