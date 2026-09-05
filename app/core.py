import re
from typing import Optional
from pathlib import Path

import bootstrap
import os
from memory.sqlite_store import SQLiteStore
from memory.conversation import ConversationStore
from memory.directives import DirectiveStore
from memory.pipeline import MemoryPipeline
from memory.query import build_retrieval_query
from memory.summarizer import summarize_turn
from thinking import triage
from thinking.orchestrator import ThinkingOrchestrator
from thinking.output_orchestrator import OutputOrchestrator
from memory.logger import get_logger
from config import ModelConfig, DEFAULT_CONFIG
from ui_types import AeveUIBridge
from thinking.budget import RunBudget, CancelToken

logger = get_logger(__name__)


def _dag_verify_mode(config) -> str:
    """"auto" | "tool" | "off" for the cross-file wiring check.

    The wiring check used to be reachable ONLY as a forced post-build step here,
    which meant it fired on builds that did not need it and never fired on the
    multi-file EDITS that did. It is a model-callable tool now
    (`verify_wiring`); this setting decides whether the automatic safety net
    still runs alongside it.

    Legacy True/False in an existing settings.json keep working: True -> "auto",
    False -> "off". An unrecognised value falls back to "auto" with a warning
    rather than silently disabling the gate.
    """
    raw = getattr(config, "dag_verify", "auto")
    if isinstance(raw, bool):
        return "auto" if raw else "off"
    val = str(raw or "auto").strip().lower()
    if val in ("auto", "tool", "off"):
        return val
    logger.warning("config.dag_verify=%r is not auto/tool/off; using 'auto'.", raw)
    return "auto"


# --------------------------------------------------------------------------- #
# What a turn's ending is called, and how it is labelled in memory.
#
# A run can stop for four reasons that are NOT success, and they need different
# answers from the user:
#
#   error       something broke (provider 400, bad edit, crash) -> retry may work
#   cancelled   the user pressed Stop -> nothing to fix, they chose this
#   budget      a ceiling was hit -> raise the ceiling or narrow the task
#   interrupted the process died mid-run -> resume, do not restart
#
# They all used to collapse to a single "[unfinished]" prefix and one
# "unfinished" tag, so a search for a past failure could not tell "the API was
# down" from "I stopped it myself". Each now carries its own tag AND keeps the
# umbrella "unfinished" tag, so `unfinished` still finds all of them and the
# specific tag narrows it.
#
# The umbrella tag is FIRST in every tuple on purpose - see record_interaction,
# where these are placed ahead of the content tags because the 8-tag cap was
# otherwise able to truncate the status away entirely.
_OUTCOME_TAGS = {
    "done":        (),
    "error":       ("unfinished", "error"),
    "cancelled":   ("unfinished", "cancelled"),
    "budget":      ("unfinished", "budget-exceeded"),
    "interrupted": ("unfinished", "interrupted"),
}


class AeveAgent:
    def __init__(self, db_path: Optional[str] = None, config: ModelConfig = DEFAULT_CONFIG,
                 ui_bridge: Optional[AeveUIBridge] = None,
                 project_dir: Optional[str] = None):
        bootstrap.ensure_dependencies()
        
        if db_path is None:
            from config import get_memory_db_path
            db_path = get_memory_db_path()
            
        self.config = config
        self.project_dir = os.path.abspath(project_dir or os.getcwd())
        self.budget: Optional[RunBudget] = None
        self.cancel: Optional[CancelToken] = None
        #: token/cost totals for the most recent run, for the server to attach
        #: to TASK_DONE without re-parsing the text footer
        self.last_usage: Optional[dict] = None
        
        # 1. Initialize the Input System (Memory)
        #
        # Two stores, deliberately. `memory_pipeline` is LONG-TERM memory:
        # distilled records of finished tasks, retrieved by similarity.
        # `history` is WORKING memory: the running conversation, verbatim and
        # in order. Retrieval cannot do the second job - "what did we just do"
        # is a recency question - and asking it to was why every turn started
        # from a blank slate.
        self.store = SQLiteStore(filepath=db_path)
        self.memory_pipeline = MemoryPipeline(self.store, config=self.config)
        self.history = ConversationStore(filepath=db_path)
        # Set per request; the artifact helpers read it.
        self._active_conversation_id = "default"
        
        # 2 & 3. Thinking and Output share ONE budget and ONE cancel token, so a
        # task's cost is a single number and a cancel stops both phases.
        self._ui_bridge = ui_bridge
        self.thinker = ThinkingOrchestrator(ui_bridge=ui_bridge, config=self.config)
        self.output_orchestrator = OutputOrchestrator(ui_bridge=ui_bridge, config=self.config)
        
    def stop(self, reason: str = "cancelled by user"):
        """Stop the run in flight. Safe to call from another task or thread."""
        if self.cancel:
            self.cancel.cancel(reason)

    async def process_user_request(self, task: str, project_dir: Optional[str] = None,
                                   max_steps: int = 20, max_usd: Optional[float] = None,
                                   max_seconds: Optional[float] = None,
                                   conversation_id: Optional[str] = None,
                                   project_id: Optional[str] = None,
                                   force_task_depth: Optional[str] = None):
        logger.info(f"--- New User Request: {task} ---")
        
        try:
            from memory.file_history import start_watcher
            active_dir = project_dir or self.project_dir
            if active_dir:
                # Runs on a background thread in watchdog; syncs offline changes immediately
                start_watcher(active_dir)
        except Exception as e:
            logger.warning(f"Could not start file history watcher: {e}")

        project_id = project_id or self.config.active_project_id
        conversation_id = conversation_id or "default"
        # Helpers below (_plan_gate, _execute_with_verification) write artifacts
        # scoped to this conversation and are called without it in their
        # signatures; setting it once here beats threading it through both.
        self._active_conversation_id = conversation_id
        # Flight recorder: bracket the run so every event in runs.jsonl
        # between run_start and run_end belongs to this task.
        from memory.runlog import runlog
        runlog.start_run(task, conversation_id=conversation_id,
                         project_id=project_id or "",
                         model=getattr(self.config, "thinking_model", ""))
        # Wall-clock perf report: bracket the run so "where did the time go" is
        # written to logs/perf-*.md on every exit path (flushed in the finally).
        try:
            from thinking import profiler as _prof
            _prof.start_run(task, {"model": getattr(self.config, "thinking_model", "")})
        except Exception:
            pass

        # Bind the tools to this project explicitly. This replaced os.chdir(),
        # which was process-global and let concurrent requests in different
        # projects write into each other's repositories.
        #
        # The project_id must resolve to that project's DIRECTORY here. It used
        # to be consumed only for memory scoping, so with no explicit
        # project_dir the workspace fell back to the server's CWD - Aeve's own
        # install folder. Every task then ran against the wrong tree: files the
        # user asked for landed in D:\Aeve, the prompt announced a directory
        # that had nothing to do with their project, and the model wasted
        # round trips ls-ing its way out of the confusion.
        from thinking.executor import set_workspace, reset_task_state
        if project_dir is None and project_id:
            proj = next((p for p in getattr(self.config, "projects", [])
                         if p.get("id") == project_id), None)
            if proj:
                candidates = [p for p in (proj.get("paths") or []) if p]
                if not candidates and proj.get("path"):
                    candidates = [proj["path"]]
                if candidates and os.path.isdir(candidates[0]):
                    project_dir = candidates[0]
                    logger.info(f"Workspace bound to project "
                                f"{proj.get('name', project_id)!r}: {project_dir}")
                else:
                    logger.warning(
                        f"Project {project_id} has no usable path "
                        f"({candidates!r}); falling back to {self.project_dir}")
        root = os.path.abspath(project_dir or self.project_dir)
        set_workspace(root)
        reset_task_state()

        self.budget = RunBudget(max_steps=max_steps, max_usd=max_usd,
                                max_seconds=max_seconds)
        self.cancel = CancelToken()
        for orch in (self.thinker, self.output_orchestrator):
            orch.budget = self.budget
            orch.cancel = self.cancel
        # Register the budget so sub-agent (DAG worker) model calls bill to the
        # SAME meter the UI reads -- otherwise a 42k multi-agent run shows as 8k.
        try:
            from thinking.executor import set_active_budget
            set_active_budget(self.budget)
        except Exception:
            pass

        # Recorded on every exit path, so a turn that fails is still remembered.
        decision_summary = ""
        final_summary = ""
        outcome = "error"
        persisted = False
        run_state = None      # durable resume journal, created once mode==TASK

        try:
            # --- PHASE 0: WORKING MEMORY ---
            # The conversation so far, verbatim. Empty on the first turn, which
            # is a normal state and not a failure.
            history = self.history.load(conversation_id)
            if history:
                logger.info(f"Working memory: {len(history)} prior message(s) "
                            f"in conversation {conversation_id}.")

            # --- ACTIVE SET: what "it" refers to --------------------------- #
            # The turn number is derived from the history rather than kept in a
            # counter: it survives a restart, cannot drift out of sync with the
            # conversation it describes, and is exactly the "prompt recency" the
            # ranking wants. An empty history means a new conversation, so any
            # stale entries from a previous one with the same id are dropped.
            try:
                from thinking import active_set
                turn = sum(1 for m in history if m.get("role") == "user")
                if not history:
                    active_set.reset(conversation_id)
                active_set.bind(conversation_id, turn)
                if getattr(self.config, "active_set", True):
                    active_set.attach_symbol_provider()
            except Exception as e:
                logger.debug(f"Active set not bound: {e}")

            # --- AUTO-RESUME CHECK ---
            # Even before routing happens, check if the previous memory is crashed or interrupted.
            # If it is, inject the live log (resume prompt) so the router knows we crashed and 
            # can seamlessly fix that memory instead of treating "try again" as casual chat.
            try:
                from thinking.run_state import interrupted, resume_prompt
                from thinking.executor import workspace_root
                st = interrupted(workspace_root())
                if st and force_task_depth not in (triage.DIRECT, triage.DELIBERATE):
                    logger.info("Found interrupted run state. Injecting live log into prompt before routing.")
                    _rp = resume_prompt(st) or ""
                    # BOUND the injected resume log. Each cancel+re-run re-injects
                    # the prior interrupted run's live log; unbounded, that
                    # compounds every retry (a run above hit ~120k input tokens /
                    # ~13k per step and forced mid-run compaction). Keep the head
                    # (original task + why it stopped) and the tail (most recent
                    # progress), drop the bloated middle.
                    _cap = 6000
                    if len(_rp) > _cap:
                        _rp = (_rp[: _cap // 2]
                               + "\n\n…[earlier resume log trimmed to keep the "
                                 "context lean across retries]…\n\n"
                               + _rp[-_cap // 2:])
                    task = f"{_rp}\n\nUser's follow-up prompt:\n{task}"
            except Exception as e:
                logger.debug(f"Auto-resume check failed: {e}")

            # --- TRIAGE: how much machinery does this turn need? ---
            # Not every message is a coding task. "hi" used to cost three model
            # calls, ~10.5k tokens and 107 seconds, and produced a trade-off
            # matrix weighing one option against itself.
            router_model = (getattr(self.config, "router_model", None)
                            or getattr(self.config, "thinking_model", None))
            with self.budget.phase("triage") as ph:
                # One routing decision answers two questions: what KIND of turn
                # (chat / ask / task), and for tasks, what DEPTH ΓÇö does it need
                # the research loop and trade-off matrix, or can it go straight
                # to execution? Measured on a greenfield "write tetris and
                # build it": those two stages cost ~90s and contributed nothing
                # the execution phase could not do for itself. At most one
                # router-model call, none for pattern-matched turns.
                if force_task_depth in (triage.DIRECT, triage.DELIBERATE):
                    # the caller (e.g. /resume, whose research is already paid
                    # for and journaled) knows the depth ΓÇö no routing needed
                    mode, depth = triage.TASK, force_task_depth
                    ph.detail = f"ΓåÆ task/{depth} (set by caller, no model call)"
                else:
                    mode, depth = await triage.route(
                        task, history, model=router_model, budget=self.budget,
                        deliberation=getattr(self.config, "deliberation", "auto"))
                    # A greenfield BUILD has nothing on disk to research. When the
                    # router sends one to DELIBERATE, the research phase just
                    # explores an empty folder -- ls, skeleton a file that does not
                    # exist, search memory, and spin on `echo` bash calls -- for
                    # ~8 model calls and tens of thousands of tokens before it ever
                    # builds. Force it DIRECT: the direct path plans, then the
                    # auto-DAG builds. wants_plan() is exactly the greenfield signal
                    # (a create verb + a new artifact), so this cannot fire for a
                    # task that references existing code.
                    if mode == triage.TASK and depth == triage.DELIBERATE:
                        try:
                            from thinking import planner
                            if planner.wants_plan(task):
                                depth = triage.DIRECT
                        except Exception:
                            pass
                    ph.detail = f"→ {mode}" + (f"/{depth}" if depth else "") + f" (classified by {router_model})"

            if mode == triage.CHAT:
                logger.info("Triage: conversational turn ΓÇö skipping the pipeline.")
                with self.budget.phase("chat") as ph:
                    final_summary = await triage.chat_reply(
                        task, history, model=router_model,
                        project_rules=self.thinker.project_rules,
                        budget=self.budget)
                    ph.detail = f"single call to {router_model}, no tools"

                # The chat path has no tools. A model that decides it needs to
                # act anyway writes the call as TEXT, and the user gets a wall
                # of escaped source instead of a file ΓÇö which is exactly what
                # "try again" produced when it was routed here. That text is
                # the model telling us the route was wrong, so take it: pay one
                # cheap call, then run the turn properly instead of printing
                # the blob.
                if triage.looks_like_tool_attempt(final_summary):
                    logger.warning("Chat reply emitted a tool call as text ΓÇö "
                                   "re-routing this turn as a task.")
                    mode = triage.TASK
                    depth = (depth or triage.heuristic_depth(task)
                             or triage.DELIBERATE)
                    final_summary = None
                else:
                    outcome = "done"
                    # Working memory and long-term memory. 
                    # The user explicitly wants chat and ask to be saved.
                    await self._persist_turn(task, "", final_summary, outcome,
                                             project_id, conversation_id,
                                             long_term=True)
                    persisted = True
                    logger.info("Run cost:\n" + self.budget.summary())
                    return final_summary + self._usage_footer()

            # --- PHASE 1: LONG-TERM MEMORY ---
            logger.info("PHASE 1: Retrieving Context via 3-Tier Router...")
            with self.budget.phase("memory"):
                # "try again from where you left off" is a sentence about
                # retrying, not about the work; searching with it verbatim finds
                # nothing. Working memory supplies the missing subject.
                retrieval_query = await build_retrieval_query(
                    task, history, model=router_model, budget=self.budget)
                if retrieval_query != task:
                    logger.info(f"Retrieval query expanded from history: "
                                f"{retrieval_query[:120]!r}")
                # Scoped to this project. This conversation is excluded only up
                # to the working-memory window: its recent turns are in
                # `history` verbatim (recalling a distilled copy would pay twice),
                # but turns that have scrolled OUT of the window are gone from
                # history ΓÇö there the long-term copy is the only one left, so we
                # let retrieval reach them. `elided_before` is that boundary, and
                # None (nothing elided yet) keeps the whole conversation excluded.
                convo_cutoff = self.history.elided_before(conversation_id)
                context = await self.memory_pipeline.get_context(
                    query=retrieval_query, top_k=5, project_id=project_id,
                    exclude_conversation_id=conversation_id, budget=self.budget,
                    exclude_conversation_after=convo_cutoff)

            if context:
                logger.info("Context successfully retrieved and assembled.")
            else:
                logger.info("No prior context found. Proceeding with clean slate.")
                context = "No previous context available."

            # --- MAP-REDUCE REVIEW (after recall, before the research loop) --- #
            # A "review/analyse the project" request decomposes like a build:
            # review each file in one bounded single-shot call, then synthesise.
            # We run it HERE -- AFTER recall so the synthesis has the project's
            # remembered context (build decisions, spec, prior notes) -- but
            # BEFORE the ReAct research loop that would otherwise re-read every
            # file one turn at a time (~200k tokens / 2 min). Any non-chat turn
            # (a review routes 'ask' or 'deliberate'); CHAT already returned.
            _want_review = False
            try:
                from thinking import reviewer as _rv
                _want_review = _rv.is_review_request(task)
            except Exception:
                _rv = None
            # A structured bug-audit request ("find bugs", "audit ... fix") takes
            # precedence over the prose reviewer when both would match.
            # The fused auditor (combine + mix) is the purpose-built path for
            # "find/fix bugs". Fire it for an EXPLICIT audit request ("find bugs",
            # "audit") AND for an implicit repair of an existing project ("fix the
            # bugs in the C code") -- that is exactly what the tool is for. For
            # the implicit case we only SHORT-CIRCUIT on it if it actually finds
            # something actionable; otherwise we fall through to targeted editing.
            _want_audit = False
            _explicit_audit = False
            _fix_existing = False          # hoisted: gates the greenfield planner below
            try:
                if bool(getattr(self.config, "audit", True)):
                    from thinking import auditor as _au
                    from thinking import scope_guard as _sg_a
                    from thinking.executor import workspace_root as _wsr_a
                    _explicit_audit = _au.is_audit_request(task)
                    _fix_existing = _sg_a.is_fix_existing(task, _wsr_a())
                    _want_audit = _explicit_audit or _fix_existing
                else:
                    _au = None
            except Exception:
                _au = None
            if (_want_review and not _want_audit
                    and not (self.cancel and self.cancel.cancelled)):
                try:
                    from thinking.executor import workspace_root as _wsr
                    _files = _rv.collect_source(_rv.scope_root(_wsr(), task))
                    if len(_files) >= 2:
                        _rmodel = str(getattr(self.config, "thinking_model",
                                              "") or "").strip()
                        _fast = str(getattr(self.config, "router_model", "")
                                    or "").strip() or _rmodel
                        logger.info(f"Map-reduce review over {len(_files)} "
                                    f"file(s) (recall done, no research loop).")
                        with self.budget.phase("research"):
                            _review = await _rv.map_reduce_review(
                                _files, task, _rmodel, budget=self.budget,
                                fast_model=_fast, memory_context=context)
                        if (_review or "").strip():
                            outcome = "done"     # mark success BEFORE the early
                                                 # return, or run-end records 'error'
                            await self._persist_turn(
                                task, "", _review, "done", project_id,
                                conversation_id, long_term=True)
                            persisted = True
                            logger.info("Run cost:\n" + self.budget.summary())
                            return _review + self._usage_footer()
                except Exception as e:
                    logger.warning(f"Map-reduce review skipped: {e}")

            # --- FUSED AUDIT (find/​fix bugs, after recall) --- #
            # A "find bugs / audit" request is NOT a free-form build: it is a
            # LOCATE -> ENRICH -> JUDGE(fuse) -> FIX pipeline over deterministic
            # signals (type check + graph seams + AST patterns), scored by how
            # many INDEPENDENT signals agree at a site. We run it HERE (after
            # recall, before the ReAct loop) for the same reason as the review:
            # the whole-repo scan is bounded and cheap, and the research loop
            # would otherwise re-read every file one turn at a time.
            if _want_audit and not (self.cancel and self.cancel.cancelled):
                try:
                    from thinking.executor import workspace_root as _wsr
                    _root = _wsr()
                    # narrow to the sub-project the task names (e.g. "fix
                    # ultrajson") so the audit/fix touches only that tree, not
                    # sibling projects in the same workspace.
                    try:
                        from thinking.reviewer import scope_root as _scope
                        _root = _scope(_root, task)
                    except Exception:
                        pass
                    _amodel = str(getattr(self.config, "thinking_model", "")
                                  or "").strip()
                    _fxmodel = str(getattr(self.config, "fixer_model", "")
                                   or "").strip()
                    # Fast tier for the analyzer's triage/deep fan-out; the strong
                    # _amodel is reserved for the single synthesis gate.
                    _fastmodel = str(getattr(self.config, "router_model", "")
                                     or "").strip()
                    _atype = bool(getattr(self.config, "audit_type_check", True))
                    logger.info(f"Fused audit (combine+mix) over {_root} "
                                f"(recall done, no research loop).")
                    _ask_cb = getattr(self.output_orchestrator,
                                      "ask_user_string_callback", None)
                    with self.budget.phase("research"):
                        _findings, _report = await _au.audit_and_fix(
                            _root, task, model=_amodel, fixer_model=_fxmodel,
                            budget=self.budget, min_confidence="MEDIUM",
                            run_type=_atype, fast_model=_fastmodel,
                            ask_user=_ask_cb)
                    # Short-circuit on the auditor when the user EXPLICITLY asked
                    # to audit, or when it actually surfaced actionable findings.
                    # For an implicit "fix it" where the deterministic signals
                    # found nothing to act on, DON'T return an empty "no bugs"
                    # report -- fall through to targeted in-place editing so the
                    # bug still gets diagnosed and fixed.
                    _actionable = any(
                        getattr(f, "confidence", "") in ("HIGH", "MEDIUM")
                        for f in (_findings or []))
                    if (_report or "").strip() and (_explicit_audit or _actionable):
                        outcome = "done"
                        await self._persist_turn(
                            task, "", _report, "done", project_id,
                            conversation_id, long_term=True)
                        persisted = True
                        logger.info("Run cost:\n" + self.budget.summary())
                        return _report + self._usage_footer()
                    logger.info("Fused audit found nothing high-confidence to act "
                                "on; falling through to targeted in-place editing.")
                except Exception as e:
                    logger.warning(f"Fused audit skipped: {e}")

            # --- TASK PREAMBLE: checkpoint + resume journal ---
            # Both task paths (direct and deliberate) get a recovery point
            # BEFORE anything can change on disk, and a durable run-state
            # journal so an interruption is resumable instead of a restart.
            if mode == triage.TASK:
                run_state = self._start_task_state(task, conversation_id,
                                                   project_id)
                await self._task_start_checkpoint(task)

            # --- FAST PATH: DIRECT EXECUTION ---
            # Triage judged this task self-contained: no research loop, no
            # trade-off matrix. The execution phase has the full read-tool set,
            # so anything it turns out to need it reads on the spot, and the
            # memory context rides along since no research phase saw it.
            if mode == triage.TASK and depth == triage.DIRECT:
                logger.info("PHASE 2 skipped (direct task) ΓÇö executing now.")
                # A FIX-EXISTING task is repair, not construction: the decision must
                # steer the model to LOCATE the defect in the real files and EDIT
                # them in place, never to draft a fresh layout. Without this the
                # generic "direct implementation" wording + the greenfield planner
                # below produced a "create NEW setup.py / encoder.c / __init__.py"
                # plan for a repo whose real code lives elsewhere -- i.e. a rewrite,
                # exactly what the task forbade.
                if _fix_existing:
                    decision_summary = (
                        "Repair existing code IN PLACE. The project already exists "
                        "on disk; find the specific defects in the REAL files and "
                        "fix them with aeve_edit. Do NOT create new files, do NOT "
                        "re-implement or re-scaffold the project, do NOT replace an "
                        "existing implementation. Read the actual files first, then "
                        "make minimal targeted edits and verify.")
                else:
                    decision_summary = (
                        "Direct implementation. Do exactly what the task asks. "
                        "Read any existing code you need first, then make the "
                        "change and verify it.")
                # A greenfield build skips RESEARCH for good reason ΓÇö nothing on
                # disk to read ΓÇö but skipping PLANNING too is what makes the
                # model improvise the file layout mid-build and flail
                # (re-opening its own half-written files, re-deciding the
                # structure). One planning call turns the task into a concrete
                # file-by-file plan; it goes through the SAME approval gate the
                # deliberate path uses (written to implementation_plan.md, shown,
                # correctable) and is then handed to execution as the decision to
                # implement. Gated to substantial builds ΓÇö a small scoped fix
                # stays direct and fast ΓÇö and fully best-effort: any failure
                # leaves the plain one-line decision above untouched.
                # NEVER for a fix-existing task: drafting a file-by-file "create"
                # plan for a repair is what turns "fix the bug" into "rewrite the
                # project". Repairs go straight to targeted in-place editing.
                did_plan = False
                plan = None
                if getattr(self.config, "plan_direct", True):
                    from thinking import planner
                    if _fix_existing:
                        # FIX-MODE plan: hand the planner the REAL file list and the
                        # repair prompt, so it plans [MODIFY] edits to existing
                        # paths -- never a greenfield "[NEW] setup.py / encoder.c"
                        # rebuild. This is the repair counterpart to the greenfield
                        # plan below; the greenfield prompt is never used on a fix.
                        _rmap = self._repo_file_list(task)
                        with self.budget.phase("planning") as ph:
                            plan = await planner.plan_task(
                                task, memory_context=context, config=self.config,
                                budget=self.budget, repo_map=_rmap, fix_mode=True,
                                cancel=self.cancel)
                            ph.detail = ("drafted a repair plan" if plan
                                         else "no repair plan produced")
                    elif planner.wants_plan(task):
                        with self.budget.phase("planning") as ph:
                            plan = await planner.plan_task(
                                task, memory_context=context,
                                config=self.config, budget=self.budget,
                                cancel=self.cancel)
                            ph.detail = ("drafted an implementation plan"
                                         if plan else "no plan produced")
                if plan:
                    if run_state:
                        run_state.phase("planning", decision=plan)
                    gated = await self._plan_gate(task, plan, None)
                    if gated is None:
                        final_summary = ("ΓÅ╣ Plan cancelled before "
                                         "execution ΓÇö nothing was "
                                         "changed.")
                        outcome = "cancelled"
                        if run_state:
                            run_state.done()
                        with self.budget.phase("saving") as ph:
                            ph.detail = "recording the cancelled plan"
                            await self._persist_turn(
                                task, "(plan cancelled)", final_summary,
                                outcome, project_id, conversation_id,
                                failure="the user rejected the plan at "
                                        "the approval gate")
                        persisted = True
                        return final_summary + self._usage_footer()
                    decision_summary = gated
                    did_plan = True
                final_summary = await self._execute_with_verification(
                    task, decision_summary, history=history,
                    memory_context=context, direct=True, run_state=run_state,
                    build_check=did_plan)
                outcome = "done"
                if run_state:
                    run_state.done()

                await self.learn_directives(task)
                with self.budget.phase("saving") as ph:
                    ph.detail = "summarising the turn and updating the memory index"
                    await self._persist_turn(task, decision_summary, final_summary,
                                             outcome, project_id, conversation_id)
                persisted = True
                logger.info("Run cost:\n" + self.budget.summary())
                return final_summary + self._usage_footer()

            # --- PHASE 2: THINKING ---
            # `ask` is a question about the code: it needs the research tools,
            # but weighing architectural options for "what does this do?" is
            # theatre, and the execution phase has nothing to execute.
            logger.info(f"PHASE 2: Thinking ({mode} mode)...")
            if run_state:
                run_state.phase("research")
            architectural_decision = await self.thinker.process_task(
                task=task, memory_context=context, history=history,
                skip_tradeoff=(mode == triage.ASK))
            decision_summary = architectural_decision.decision_summary

            logger.info(f"Final Decision from Thinking Phase: {architectural_decision}")

            if mode == triage.ASK:
                logger.info("Triage: read-only question ΓÇö skipping the execution phase.")
                final_summary = decision_summary
                outcome = "done"
                with self.budget.phase("saving") as ph:
                    ph.detail = "summarising the turn and updating the memory index"
                    await self._persist_turn(task, decision_summary, final_summary,
                                             outcome, project_id, conversation_id)
                persisted = True
                logger.info("Run cost:\n" + self.budget.summary())
                return final_summary + self._usage_footer()

            # --- PLAN GATE (gap #12) ---
            # The trade-off matrix fires AFTER research and presents options;
            # this is the step-before-spend: the chosen approach is shown for
            # approval/adjustment BEFORE execution pays for tokens and edits.
            # "auto" gates deliberate tasks whose matrix did NOT already stop
            # for the user (an ambiguous matrix has just asked); unattended
            # runs proceed on timeout, so the gate never strands a run.
            decision_summary = await self._plan_gate(
                task, decision_summary, architectural_decision)
            if decision_summary is None:
                final_summary = ("ΓÅ╣ Plan cancelled before execution ΓÇö nothing "
                                 "was changed.")
                # Not "done": no work happened. Labelling it cancelled is what
                # lets a later "what did we decide about X?" see that the plan
                # was rejected rather than carried out.
                outcome = "cancelled"
                if run_state:
                    run_state.done()
                with self.budget.phase("saving") as ph:
                    ph.detail = "recording the cancelled plan"
                    await self._persist_turn(task, "(plan cancelled)",
                                             final_summary, outcome,
                                             project_id, conversation_id,
                                             failure="the user rejected the "
                                                     "plan at the approval gate")
                persisted = True
                return final_summary + self._usage_footer()

            # --- PHASE 3: OUTPUT ---
            logger.info("PHASE 3: Output Phase (Executing Changes)...")
            final_summary = await self._execute_with_verification(
                task, decision_summary, history=history, run_state=run_state)
            outcome = "done"
            if run_state:
                run_state.done()

            # Capture any standing instruction the user gave, so it applies to
            # future tasks. Best-effort: never let this fail a completed task.
            await self.learn_directives(task)

            # Persist BEFORE the footer is rendered: the summariser is itself a
            # model call, and a "total everything" figure that omits the last
            # call made is wrong in the direction that flatters us. Wrapped in
            # a phase so the UI shows "Saving memoryΓÇª" instead of hanging
            # silently on what used to be an invisible 45-second cold load.
            with self.budget.phase("saving") as ph:
                ph.detail = "summarising the turn and updating the memory index"
                await self._persist_turn(task, decision_summary, final_summary,
                                         outcome, project_id, conversation_id)
            persisted = True

            logger.info("Run cost:\n" + self.budget.summary())
            return final_summary + self._usage_footer()

        except Exception as e:
            logger.error(f"Pipeline failed during task execution: {e}", exc_info=True)
            # Not every non-success is a fault. A Stop is the user's decision
            # and a ceiling is the user's configuration; filing either under
            # "error" tells the next turn to retry something that was working
            # as intended. Classify once, here, where the exception type is
            # still available.
            from thinking.budget import Cancelled, BudgetExceeded
            if isinstance(e, Cancelled):
                outcome = "cancelled"
            elif isinstance(e, BudgetExceeded):
                outcome = "budget"
            else:
                outcome = "error"
            # A run that died still spent everything it spent getting there,
            # and that is exactly when you want to see the number.
            final_summary = f"Error: Pipeline failed ΓÇö {str(e)}"
            with self.budget.phase("saving") as ph:
                ph.detail = f"recording the {outcome} attempt so 'try again' can find it"
                await self._persist_turn(task, decision_summary, final_summary,
                                         outcome, project_id, conversation_id,
                                         failure=str(e))
            persisted = True
            logger.info("Run cost:\n" + self.budget.summary())
            return final_summary + self._usage_footer()

        finally:
            # Safety net for the paths that bypass both branches above -
            # cancellation, KeyboardInterrupt, anything deriving from
            # BaseException rather than Exception.
            #
            # `record_interaction` used to be the last statement inside `try`,
            # so any exception - a provider 400, a rate limit, a cancel -
            # skipped it. Every failed run vanished, the database stayed empty,
            # and retrieval kept reporting "no prior context" forever. A failed
            # attempt is also precisely what you want recalled when the user
            # says "try again".
            if not persisted:
                try:
                    await self._persist_turn(
                        task, decision_summary,
                        final_summary or "(interrupted)", "interrupted",
                        project_id, conversation_id,
                        failure=(self.budget.stop_reason
                                 or "the run ended without reaching an exit path"))
                except BaseException as e:
                    logger.warning(f"Could not record interrupted turn: "
                                   f"{type(e).__name__}: {e}")
                outcome = "interrupted"

            # Detach the resume journal from this task's context. The FILE is
            # deliberately left behind on an interrupted run ΓÇö its survival is
            # exactly what /resume reads; a clean finish already cleared it.
            try:
                from thinking.run_state import activate as _rs_activate
                _rs_activate(None)
            except Exception:
                pass

            # Close the flight-recorder bracket on EVERY exit path, so a run
            # that was cancelled or crashed still ends with a run_end row
            # carrying its outcome, stop reason and totals.
            try:
                runlog.end_run(
                    outcome=outcome, seconds=self.budget.elapsed,
                    stop_reason=self.budget.stop_reason,
                    usage=self.last_usage or self.budget.as_dict())
            except Exception:
                pass

            # Flush the wall-clock perf report for this run (best-effort).
            try:
                from thinking import profiler as _prof
                _report = _prof.end_run(outcome=outcome)
                # The run's own timing report is a thing the user refers to
                # ("read the timelog of this thing"), and nothing else would
                # ever put it in the active set: no tool read or wrote it.
                if _report:
                    try:
                        from thinking import active_set
                        active_set.note(_report, active_set.RUN,
                                        summary="timing report for the run "
                                                "that just finished")
                    except Exception:
                        pass
                if _report:
                    logger.info(f"perf report written: {_report}")
            except Exception:
                pass

    # ------------------------------------------------------------------ #
    # Task machinery: checkpoints, resume journal, plan gate, verification
    # ------------------------------------------------------------------ #

    def _start_task_state(self, task, conversation_id, project_id):
        """Durable resume journal for this run (gap #5). Best-effort."""
        try:
            from thinking.executor import workspace_root
            from thinking.run_state import RunStateWriter, activate
            writer = RunStateWriter(workspace_root(), task,
                                    conversation_id=conversation_id or "",
                                    project_id=project_id or "")
            activate(writer)
            return writer
        except Exception as e:
            logger.debug(f"run-state journal unavailable: {e}")
            return None

    async def _task_start_checkpoint(self, task):
        """A recovery point before anything can change on disk (gap #1)."""
        if not getattr(self.config, "checkpoints", True):
            return
        try:
            import asyncio
            import checkpoints as cp
            from thinking.executor import workspace_root
            mgr = cp.manager_for(workspace_root())
            await asyncio.to_thread(mgr.snapshot, cp.task_start_label(task))
        except Exception as e:
            logger.warning(f"task-start checkpoint failed (continuing): {e}")

    def _repo_file_list(self, task: str, cap: int = 200) -> str:
        """Newline-joined list of the REAL source/build files under the task's
        scoped project root, for the fix-mode planner. Gives the planner the true
        paths to MODIFY so it can't invent a greenfield layout. Best-effort."""
        import os as _os
        try:
            from thinking.executor import workspace_root as _wsr
            root = _wsr()
            try:
                from thinking.reviewer import scope_root as _scope
                root = _scope(root, task)
            except Exception:
                pass
        except Exception:
            return ""
        _SRC = {".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".py", ".js",
                ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".rb", ".php",
                ".cs", ".swift", ".kt", ".scala", ".m", ".mm"}
        _NAMES = {"setup.py", "makefile", "cmakelists.txt", "pyproject.toml",
                  "meson.build", "cargo.toml", "package.json", "build.gradle"}
        _SKIP = {"__pycache__", ".git", ".venv", "venv", "node_modules", ".aeve",
                 "build", "dist", ".pytest_cache", ".mypy_cache", "site-packages"}
        rows = []
        try:
            for dp, dns, fns in _os.walk(root):
                dns[:] = [d for d in dns if d not in _SKIP]
                for f in fns:
                    if (_os.path.splitext(f)[1].lower() in _SRC
                            or f.lower() in _NAMES):
                        rel = _os.path.relpath(_os.path.join(dp, f), root)
                        rows.append(rel.replace("\\", "/"))
                if len(rows) > cap * 3:
                    break
        except Exception:
            return ""
        return "\n".join(sorted(rows)[:cap])

    async def _plan_gate(self, task, decision_summary, architectural_decision):
        """
        Show the chosen approach for approval before execution (gap #12).

        Returns the (possibly user-adjusted) decision summary, or None when
        the user cancelled. Never blocks an unattended run: the bridge's
        default and the timeout both mean "proceed".
        """
        gate = getattr(self.config, "plan_gate", "auto")
        if gate == "never" or self._ui_bridge is None:
            return decision_summary
        matrix = getattr(architectural_decision, "matrix", None)
        already_asked = bool(matrix is not None and
                             getattr(matrix, "is_ambiguous", False))
        if gate == "auto" and already_asked:
            return decision_summary        # the matrix just paused for input
        ask_plan = getattr(self._ui_bridge, "ask_plan_callback", None)
        if ask_plan is None:
            return decision_summary

        # The plan becomes a DOCUMENT before it becomes a question. Same text
        # either way, but written to disk it survives the turn, can be reread
        # while execution runs, and carries the decision as a record rather
        # than as a chat message that said "yes".
        artifact = None
        try:
            from thinking import artifacts
            artifact = artifacts.write(
                self._active_conversation_id or "default", artifacts.PLAN,
                "Implementation plan",
                artifacts.render_plan(task, decision_summary, matrix),
                task=task)
        except Exception as e:
            logger.warning(f"Plan artifact not written ({e}); "
                           f"falling back to an inline plan.")

        payload = {
            "kind": "plan",
            "question": "Approve this plan before execution?",
            # Kept for clients that cannot render the artifact panel ΓÇö they
            # still get the full plan text rather than an empty card.
            "context": decision_summary,
            "options": ["Proceed", "Cancel"],
            "recommended": "Proceed",
        }
        if artifact:
            payload["artifact_id"] = artifact.id
            payload["artifact_kind"] = artifact.kind
            payload["conversation_id"] = artifact.conversation_id
        try:
            answer = (await ask_plan(payload) or "proceed").strip()
        except Exception as e:
            logger.warning(f"plan gate unavailable ({e}); proceeding")
            return decision_summary
        def _record(status, note=""):
            if not artifact:
                return
            try:
                from thinking import artifacts
                artifacts.set_decision(artifact.conversation_id, artifact.id,
                                       status, note)
            except Exception:
                pass

        low = answer.lower()
        if low in ("proceed", "1", "yes", "y", "ok", "approve", "approved", "go"):
            _record("approved")
            return decision_summary
        if low in ("cancel", "2", "no", "n", "stop", "abort"):
            logger.info("Plan cancelled by the user before execution.")
            _record("rejected")
            return None
        # anything else is an ADJUSTMENT ΓÇö the user corrected course before
        # tokens were spent, which is the entire point of the gate
        logger.info(f"Plan adjusted by the user: {answer[:120]!r}")
        _record("changes", answer)
        return (f"{decision_summary}\n\nUSER ADJUSTMENTS (these override "
                f"anything above that conflicts):\n{answer}")

    async def _execute_with_verification(self, task, decision_summary,
                                         history=None, memory_context="",
                                         direct=False, run_state=None,
                                         build_check=False):
        """
        Execution + the verification loop (gap #3) + git auto-commit (gap #6).

        Execution runs as before; then the files Aeve touched are verified
        (syntax + the project's own test/build command) and failures feed a
        bounded fix loop. When the workspace is a git repo and auto-commit is
        on, the touched files are committed at the end.

        `build_check=True` (set for a PLANNED greenfield build) adds one more
        pass BEFORE the commit: syntax verification proves the files parse, but
        not that the program runs, so this writes a small non-interactive test /
        smoke check, runs it, and fixes real failures ΓÇö the difference between
        "it compiles" and "it works".
        """
        import asyncio
        from thinking.executor import (touched_files, workspace_root,
                                       execute_tool)

        # --- AUTO MAP-REDUCE DAG (planned multi-file builds) ---------------- #
        # When a file-by-file plan was drafted and approved (`build_check`) and
        # sub-agents are enabled, convert that plan into a DAG of dumb-executor
        # workers and spawn it -- instead of the Architect writing every file
        # itself in one ever-growing context. The Architect thought once (the
        # plan); each worker carries only its own slice. Deterministic: the system
        # spawns the DAG, it is not left to the model deciding to call the tool.
        # Best-effort -- if the plan will not convert to >=2 workers (or the
        # planner call fails), fall through to inline execution unchanged.
        dag_workers = None
        # Fire for any greenfield BUILD, not only the ones triage happened to
        # route DIRECT. A build that went deliberate (extra chatter in the
        # prompt, say) otherwise reached here without build_check, so the
        # deterministic planner never ran and the model improvised its own DAG --
        # which the weak model collapses into ONE worker doing everything, making
        # the blackboard contract pointless. wants_plan() is the same greenfield
        # signal the DIRECT planner uses, so the two stay in lockstep.
        try:
            from thinking.planner import wants_plan as _wants_plan
            _is_build = bool(build_check or _wants_plan(task))
        except Exception:
            _is_build = bool(build_check)

        # FIX ROUTING: a repair of an EXISTING project must NOT go through the
        # greenfield DAG builder -- those workers write whole files with
        # `aeve_write overwrite=True`, so "fix the broken C" becomes "regenerate
        # every file from scratch" (rewrites working code, hallucinates, and on a
        # wrong path fabricates a phantom tree). Route it to the inline path,
        # which reads the real files and makes targeted `aeve_edit` edits.
        _fix_inline = False
        if _is_build:
            try:
                from thinking import scope_guard as _sg
                from thinking.executor import workspace_root as _wsr
                if _sg.is_fix_existing(task, _wsr()):
                    logger.info("Fix of an existing project — routing to targeted "
                                "in-place edits, not the greenfield DAG builder.")
                    _is_build = False
                    _fix_inline = True
            except Exception as e:
                logger.debug(f"fix-routing check skipped: {e}")

        if (_is_build
                and getattr(self.config, "auto_dag", True)
                and getattr(self.output_orchestrator, "allow_sub_agents", True)
                and not (self.cancel and self.cancel.cancelled)):
            try:
                from thinking.planner import plan_to_dag
                with self.budget.phase("planning") as ph:
                    dag_workers = await plan_to_dag(
                        task, decision_summary, config=self.config,
                        budget=self.budget, cancel=self.cancel)
                    ph.detail = (f"decomposed into a {len(dag_workers)}-worker DAG"
                                 if dag_workers else "no DAG — building inline")
            except Exception as e:
                logger.warning(f"DAG planning skipped: {e}")
                dag_workers = None

        dag_ran = bool(dag_workers and len(dag_workers) >= 2)

        # --- SCOPE GUARD: don't silently REPLACE an existing implementation ----
        # A "just make it work" request must not quietly throw away the real
        # implementation and rewrite it from scratch (e.g. a broken C-extension
        # reborn as brand-new pure-Python files). If the derived build would
        # create a parallel/replacement implementation that edits none of the
        # current source, halt and ask the user to confirm scope. Deterministic,
        # zero model tokens; stands down on greenfield builds and explicit
        # rewrite requests.
        if dag_ran and getattr(self.config, "scope_guard", True) \
                and not (self.cancel and self.cancel.cancelled):
            try:
                from thinking import scope_guard as _sg
                from thinking.executor import resolve_path as _rp
                _targets = [w.get("file", "") for w in dag_workers if w.get("file")]
                _concern = _sg.guard(workspace_root(), _targets, task, resolver=_rp)
            except Exception as e:
                logger.debug(f"scope guard skipped: {e}")
                _concern = None
            if _concern:
                logger.info("Scope guard: build HALTED pending user confirmation "
                            "(paths don't exist, or it would replace the existing "
                            "implementation instead of fixing it).")
                # Return the scope question as this turn's answer. The CALLER owns
                # persistence (outcome='done') and the usage footer — persisting or
                # footer-ing here would double-count, and project_id/conversation_id
                # are not even in this method's scope (they'd raise NameError).
                return _concern

        if run_state:
            run_state.phase("execution", decision=decision_summary)
        with self.budget.phase("execution"):
            if dag_ran:
                logger.info(f"Auto-spawning a {len(dag_workers)}-worker "
                            f"map-reduce DAG from the plan.")
                cb = getattr(self.output_orchestrator, "ask_user_string_callback", None)
                final_summary = await execute_tool(
                    "invoke_subagent", {"subagents": dag_workers},
                    cb, self.output_orchestrator.mcp)
            else:
                # On a FIX routed to inline editing, forbid the model from
                # spawning the greenfield file-creation DAG (`invoke_subagent`):
                # that path writes whole files with overwrite=True and re-creates
                # exactly the "rewrite/hallucinate" problem the routing avoided,
                # bypassing the scope guard (which only fronts the TOP-level DAG).
                # A fix must be targeted aeve_edit edits, so remove sub-agents
                # from this execution's toolset.
                _prev_asa = getattr(self.output_orchestrator, "allow_sub_agents", True)
                if _fix_inline:
                    try:
                        self.output_orchestrator.allow_sub_agents = False
                        logger.info("Fix inline: sub-agent file-creation DAG "
                                    "disabled — targeted edits only.")
                    except Exception:
                        pass
                try:
                    final_summary = await self.output_orchestrator.process_execution(
                        task, decision_summary, history=history,
                        memory_context=memory_context, direct=direct)
                finally:
                    if _fix_inline:
                        try:
                            self.output_orchestrator.allow_sub_agents = _prev_asa
                        except Exception:
                            pass

        cancelled = bool(self.cancel and self.cancel.cancelled)
        verify_setting = str(getattr(self.config, "verify", "auto"))
        max_rounds = max(0, int(getattr(self.config, "verify_max_rounds", 2) or 0))
        workspace = workspace_root()
        verify_note = ""          # what the checkers said, for the completion check
        completion_note = ""      # the completion verdict, for the walkthrough
        commit_sha = ""           # set when git auto-commit ran

        # The legacy verify -> ReAct-repair loop below runs a FULL agent loop
        # (`process_execution`: bash/read/edit, dozens of turns, whole growing
        # context re-sent each step -- hundreds of thousands of tokens on a big
        # build). It must run ONLY as the fallback, when the deterministic
        # dual-gate + targeted-region-fixer path (which handles every planned/DAG
        # build far more cheaply) will NOT run. Otherwise both fire and the
        # expensive one does redundant work before the cheap one even starts.
        _wiring_mode = _dag_verify_mode(self.config)
        _static_gate = ((build_check or dag_ran)
                        and _wiring_mode == "auto"
                        and verify_setting.lower() != "off")
        if (not cancelled and verify_setting.lower() != "off" and touched_files()
                and not _static_gate):
            from thinking.verify import run_verification
            for round_no in range(max_rounds + 1):
                if run_state:
                    run_state.phase("verify")
                    run_state.progress(touched=touched_files())
                with self.budget.phase("verify") as ph:
                    report = await run_verification(
                        workspace, touched_files(), setting=verify_setting)
                    ph.detail = report.summary()
                verify_note = report.summary()
                if report.ok or not report.ran:
                    if report.ran and report.ok:
                        final_summary += f"\n\nΓ£ô Verified: {report.summary()}"
                    elif report.unchecked:
                        # nothing could check these files ΓÇö say so instead of
                        # implying they were verified
                        final_summary += (f"\n\nΓÜá Not verified ΓÇö no checker "
                                          f"available for: "
                                          f"{', '.join(report.unchecked[:5])}. "
                                          f"Install the language's compiler "
                                          f"(e.g. g++) to enable this.")
                    break
                if round_no >= max_rounds or (self.cancel and self.cancel.cancelled):
                    final_summary += (f"\n\nΓÜá Verification still failing after "
                                      f"{round_no} fix round(s): "
                                      f"{report.summary()}\n"
                                      f"{report.feedback()[:1500]}")
                    break
                try:
                    from thinking.hooks import fire as fire_hooks
                    fire_hooks(workspace, "verify_failed",
                               {"round": round_no + 1,
                                "output": report.feedback()[:2000]})
                except Exception:
                    pass
                logger.info(f"Verification failed; fix round "
                            f"{round_no + 1}/{max_rounds}.")
                fix_task = (
                    "The change you just made FAILS verification. Fix only "
                    "what these failures point at ΓÇö do not refactor, do not "
                    "touch unrelated code, and do not weaken tests to make "
                    "them pass.\n\nVERIFICATION OUTPUT:\n" + report.feedback())
                if run_state:
                    run_state.phase("execution")
                with self.budget.phase("execution"):
                    fix_summary = await self.output_orchestrator.process_execution(
                        fix_task,
                        "Make the smallest change that makes verification pass.",
                        history=history, direct=True)
                final_summary += (f"\n\n[verify round {round_no + 1}] "
                                  f"{(fix_summary or '').strip()[:400]}")

        # --- DUAL STATIC GATE (planned / DAG builds) --------------------- #
        # A map-reduce DAG's characteristic failure is files that DON'T WIRE
        # together: worker A wrote `from storage import save_expense`, but
        # worker B named its function `store_expense`; or one defines
        # `Commit(tree_sha, ...)` and another calls `Commit(tree=...)`. Each
        # file parses alone; the break lives only in the seam between them --
        # the one seam no single worker's context holds. That is a STATIC fact,
        # so it costs ZERO model calls. We check it with TWO gates and combine
        # them (see thinking/dualgate.py):
        #   * SEMANTIC -- the language's own type-checker (pyright / tsc / rustc
        #     / g++ / ...). When present it is AUTHORITATIVE and MULTI-LANGUAGE:
        #     it catches signature, type, undefined-name and unresolved-import
        #     bugs -- including attribute reads (`commit.parent`) the ast gate
        #     can't see -- for $0 (a local process, no API money).
        #   * STRUCTURAL -- ast import-resolve + signature check. No toolchain
        #     needed, Python-only, shallower; it fills the silence where the
        #     type-checker is missing or skipped a file.
        # Combine = authority + fallback: keep every semantic error; keep a
        # structural error only for a file the checker did NOT vouch clean.
        # This REPLACES the old model-driven smoke test on the DAG path: a clean
        # result spends nothing; only a concrete break buys ONE targeted fix,
        # re-checked deterministically. `static_ok` stays None when the gate did
        # not run, which lets the model smoke-test below act purely as fallback.
        static_ok = None
        # A local fixer model (config.fixer_model; empty = off) is the cheap
        # first responder to a broken build. It is warmed on the FIRST error
        # seen -- never on a clean build -- and left to unload when idle, so it
        # is not held resident between builds.
        fixer_model = str(getattr(self.config, "fixer_model", "") or "").strip()
        _fixer_warmed = [False]

        def _warm_fixer():
            if fixer_model and not _fixer_warmed[0]:
                _fixer_warmed[0] = True
                try:
                    from thinking import fixer as _fx
                    asyncio.create_task(_fx.warm_up(fixer_model))
                except Exception:
                    pass

        # SAFETY NET, not the only way in. `verify_wiring` is a tool the model
        # calls when it judges the seam worth checking (its schema carries the
        # example cases). This automatic pass exists so a build that never
        # thought to call it still gets the cheap check -- set dag_verify="tool"
        # to hand the decision to the model entirely.
        if ((build_check or dag_ran) and not (self.cancel and self.cancel.cancelled)
                and _wiring_mode == "auto"
                and verify_setting.lower() != "off" and touched_files()):
            try:
                from thinking import dualgate as _dg
                # The UNIVERSAL STRUCTURAL LAYER (aeve_flow repo graph) runs
                # alongside the dual gate. It adds two things a per-file checker
                # can't: (a) cross-file WIRE-BREAK detection for EVERY language
                # (an unresolved project call the toolchain never saw), and (b)
                # BLAST-RADIUS expansion -- given one broken site, every other
                # site using that symbol, so the fixer reconciles the whole seam
                # in one pass instead of tripping the gate once per caller. It is
                # best-effort: any failure leaves the dual gate's result as-is.
                _flow_on = getattr(self.config, "flow_refs", True)
                try:
                    from thinking import blast as _bl
                except Exception:
                    _bl, _flow_on = None, False

                def _collect(dres):
                    """Current error set = dual-gate errors + fresh multi-language
                    wire-breaks, plus the repo graph (or None). Wire-breaks are
                    vetoed on files the type-checker vouched clean, and tagged
                    `_wire` so the oscillation breaker can tell an unconfirmed
                    structural warning from a trusted semantic error."""
                    errs = list(dres.errors)
                    graph = None
                    if _flow_on and _bl is not None:
                        try:
                            graph = _bl.build_graph(list(touched_files()), workspace)
                            have = {(e.get("file"), e.get("line")) for e in errs}
                            for e in _bl.wire_breaks(
                                    graph, vouched=set(getattr(dres, "vouched", []))):
                                if (e["file"], e["line"]) not in have:
                                    e["_wire"] = True
                                    errs.append(e)
                            # beyond-top-level relative imports: a guaranteed
                            # ImportError at launch; high-confidence, so NOT
                            # tagged `_wire` (never downgraded by the breaker).
                            for e in _bl.relative_import_breaks(
                                    list(touched_files()), workspace):
                                if (e["file"], e["line"]) not in have:
                                    errs.append(e)
                        except Exception:
                            graph = None
                    return errs, graph

                def _sig(errs):
                    return frozenset((e.get("file"), e.get("line")) for e in errs)

                with self.budget.phase("verify") as ph:
                    dres = _dg.static_check(list(touched_files()), workspace)
                    ph.detail = dres.note
                errs0, graph = _collect(dres)
                static_ok = dres.ok and not errs0
                if not errs0:
                    final_summary += f"\n\nΓ£ô Dual gate: {dres.note}"
                else:
                    logger.info(f"Static layer found {len(errs0)} issue(s) "
                                f"({dres.semantic_files} file(s) type-checked).")
                    _warm_fixer()          # first error seen -> start the model
                    from thinking import fixer as _fx
                    # Both fix tiers use the SAME targeted single-shot fixer -- it
                    # reads only the affected file's block (+ relations) and edits
                    # it, never a whole-repo ReAct loop. Tier 1 = cheap local model
                    # (if configured); Tier 2 = the main model, same mechanism.
                    for _tier, _model in (("local", fixer_model),
                                          ("main", str(getattr(self.config,
                                           "thinking_model", "") or "").strip())):
                        if not _model or static_ok or not errs0:
                            continue
                        try:
                            # expand to the whole blast radius before fixing, so
                            # the seam is reconciled in one pass (over-common
                            # symbols are capped / confined -- fix #1)
                            errs = errs0
                            if graph is not None:
                                try:
                                    errs, _add, _skip = _bl.expand(graph, errs0)
                                    if _skip:
                                        logger.info(f"blast-radius skipped over-"
                                                    f"common: {', '.join(_skip)}")
                                except Exception:
                                    errs = errs0
                            pre_sig = _sig(errs0)
                            if run_state and _tier == "main":
                                run_state.phase("execution")
                            _ph = "verify" if _tier == "local" else "execution"
                            with self.budget.phase(_ph) as ph:
                                n = await _fx.repair_errors(
                                    workspace, errs, _model, budget=self.budget)
                                ph.detail = f"{_tier} fixer rewrote {n} file(s)"
                            with self.budget.phase("verify") as ph:
                                dres = _dg.static_check(list(touched_files()),
                                                        workspace)
                                ph.detail = dres.note
                            errs0, graph = _collect(dres)
                            static_ok = dres.ok and not errs0
                            if static_ok:
                                final_summary += (f"\n\nΓ£ô Static layer "
                                                  f"({_tier}-fixed): {dres.note}")
                                break
                            # --- OSCILLATION BREAKER (fix #4) ---
                            # The fix changed nothing (same error set, or 0 files
                            # rewritten) AND every remaining error is an unconfirmed
                            # structural wire-break -- i.e. the type-checker passed
                            # but the name-level pass disagrees. Trust the checker:
                            # treat the wire-breaks as false positives instead of
                            # deadlocking `static_ok` and inviting the model to
                            # invent a dummy definition.
                            no_progress = (n == 0 or _sig(errs0) == pre_sig)
                            if (no_progress and dres.ok and errs0
                                    and all(e.get("_wire") for e in errs0)):
                                logger.info("unconfirmed cross-file wire-break(s) "
                                            "after a no-op fix -> treating as false "
                                            "positive (type-checker vouched clean).")
                                static_ok = True
                                final_summary += ("\n\n(note: ignored unconfirmed "
                                                  "cross-file warning(s) the type-"
                                                  "checker did not corroborate)")
                                break
                        except Exception as e:
                            logger.warning(f"{_tier} static-layer fixer skipped: {e}")
                    if not static_ok:
                        _fb = dres.feedback()[:600] if errs0 else ""
                        final_summary += (f"\n\nΓÜá Static errors remain after "
                                          f"fixes:\n{_fb}")
            except Exception as e:
                logger.warning(f"Static layer skipped: {e}")

        def _enrich_runtime(report, errs):
            """Add DEFINITION-site context to a runtime traceback (where the
            missing class/method/name actually lives + its real API), so the
            fixer targets the seam instead of flailing on the call site. Uses the
            structural graph; best-effort, returns errs unchanged on any issue."""
            if not getattr(self.config, "flow_refs", True):
                return errs
            try:
                from thinking import blast as _bl
                return _bl.enrich_runtime_error(
                    list(touched_files()), workspace, report, errs)
            except Exception:
                return errs

        # --- IMPORT SMOKE (deterministic "does it RUN", still no model call) - #
        # The static check proves imports RESOLVE; it does not execute, so a
        # runtime-only bug (a stray name in __init__.py raising NameError, a
        # circular import) slips through. Import every written module in a
        # subprocess -- that runs each module's top level and its package
        # __init__ -- for ZERO model tokens. Only a real failure buys ONE
        # targeted model fix; then re-import (still free). This is what lets us
        # skip the expensive model smoke-test yet still guarantee it runs.
        if (static_ok is True and not (self.cancel and self.cancel.cancelled)
                and getattr(self.config, "import_smoke", True) and touched_files()):
            try:
                from thinking import dag_verify as _dv
                with self.budget.phase("verify") as ph:
                    ok, report = _dv.import_smoke(list(touched_files()), workspace)
                    ph.detail = ("imports run clean" if ok
                                 else "import error — one fix")
                if ok:
                    final_summary += f"\n\nΓ£ô Import smoke: {report}"
                else:
                    logger.info("Import smoke failed.")
                    _warm_fixer()          # first error seen -> start the model
                    from thinking import fixer as _fx
                    # Same targeted single-shot fixer for both tiers -- it reads
                    # only the file the traceback points at and edits it, never a
                    # whole-repo ReAct loop. Tier 1 = local model; Tier 2 = main.
                    for _tier, _model in (("local", fixer_model),
                                          ("main", str(getattr(self.config,
                                           "thinking_model", "") or "").strip())):
                        if not _model or ok:
                            continue
                        try:
                            errs = _fx.parse_traceback(report, workspace)
                            if not errs:
                                continue
                            errs = _enrich_runtime(report, errs)
                            if run_state and _tier == "main":
                                run_state.phase("execution")
                            _ph = "verify" if _tier == "local" else "execution"
                            with self.budget.phase(_ph) as ph:
                                n = await _fx.repair_errors(
                                    workspace, errs, _model, budget=self.budget)
                                ph.detail = f"{_tier} fixer rewrote {n} file(s)"
                            with self.budget.phase("verify") as ph:
                                ok, report = _dv.import_smoke(
                                    list(touched_files()), workspace)
                                ph.detail = ("imports run clean" if ok
                                             else "still failing")
                            if ok:
                                final_summary += (f"\n\nΓ£ô Import smoke "
                                                  f"({_tier}-fixed): {report}")
                        except Exception as e:
                            logger.warning(f"{_tier} import fixer skipped: {e}")
                    if not ok:
                        final_summary += (f"\n\nΓÜá Still fails to import after "
                                          f"fixes:\n{report[:900]}")
            except Exception as e:
                logger.warning(f"Import smoke skipped: {e}")

        # --- LAUNCH SMOKE (deterministic "does it RUN", still no model call) - #
        # Import smoke proves modules LOAD; it does not prove the program RUNS.
        # A wrong-arity cross-file call, a bad constructor, a missing attribute
        # -- these import fine and crash the instant the entry point executes
        # (exactly the chess `setup_from_layout()` bug). Run the entry point
        # headless with a timeout: a traceback within the timeout is a real
        # failure; reaching the timeout alive (an event loop) is a pass. Zero
        # model tokens; only a real crash buys a targeted fix.
        if (static_ok is True and not (self.cancel and self.cancel.cancelled)
                and getattr(self.config, "launch_smoke", True) and touched_files()):
            try:
                from thinking import dag_verify as _dv
                with self.budget.phase("verify") as ph:
                    ran, lreport = _dv.launch_smoke(list(touched_files()), workspace)
                    ph.detail = "runs clean" if ran else "crashes on launch — fix"
                if ran:
                    final_summary += f"\n\nΓ£ô Launch smoke: {lreport}"
                else:
                    logger.info("Launch smoke crashed.")
                    _warm_fixer()
                    from thinking import fixer as _fx
                    for _tier, _model in (("local", fixer_model),
                                          ("main", str(getattr(self.config,
                                           "thinking_model", "") or "").strip())):
                        if not _model or ran:
                            continue
                        try:
                            errs = _fx.parse_traceback(lreport, workspace)
                            if not errs:
                                continue
                            errs = _enrich_runtime(lreport, errs)
                            if run_state and _tier == "main":
                                run_state.phase("execution")
                            _ph = "verify" if _tier == "local" else "execution"
                            with self.budget.phase(_ph) as ph:
                                n = await _fx.repair_errors(
                                    workspace, errs, _model, budget=self.budget)
                                ph.detail = f"{_tier} fixer rewrote {n} file(s)"
                            with self.budget.phase("verify") as ph:
                                ran, lreport = _dv.launch_smoke(
                                    list(touched_files()), workspace)
                                ph.detail = "runs clean" if ran else "still crashing"
                            if ran:
                                final_summary += (f"\n\nΓ£ô Launch smoke "
                                                  f"({_tier}-fixed): {lreport}")
                        except Exception as e:
                            logger.warning(f"{_tier} launch fixer skipped: {e}")
                    if not ran:
                        final_summary += (f"\n\nΓÜá Still crashes on launch after "
                                          f"fixes:\n{lreport[:900]}")
            except Exception as e:
                logger.warning(f"Launch smoke skipped: {e}")

        # --- BUILD SELF-CHECK (fallback: only when static verify didn't run) #
        # The static check above proves the files parse AND wire together. It
        # does not prove the program RUNS. When the static verifier could not
        # run (disabled, or a non-DAG planned build), fall back to the old
        # model-driven smoke test: one focused pass that writes a small
        # NON-INTERACTIVE test, runs it, and fixes real failures. Skipped
        # entirely once `static_ok` is set -- that is where the token saving
        # comes from. Best-effort: it can never turn a finished build into an
        # error.
        if (static_ok is None
                and (build_check or dag_ran) and not (self.cancel and self.cancel.cancelled)
                and getattr(self.config, "build_selfcheck", True)
                and verify_setting.lower() != "off" and touched_files()):
            try:
                selfcheck_task = (
                    "The files for this task are already written and verified to "
                    "parse. Do ONE thing: prove the program actually runs.\n"
                    f"TASK: {(task or '').strip()[:400]}\n\n"
                    "- Do NOT re-read the source files -- you do not need to, and "
                    "re-reading them wastes tokens. Write ONE small, "
                    "NON-INTERACTIVE smoke test (a single `python -c ...` or a tiny "
                    "temp script) that imports the package and exercises the main "
                    "happy path ONCE. Never open a window, start a server, or wait "
                    "for input.\n"
                    "- Run it ONCE with bash (with a timeout) and read the output.\n"
                    "- ONLY if it errors, make the smallest fix to the real code "
                    "and run it ONE more time. Do not loop, do not re-verify files "
                    "that already passed, do not add features.\n"
                    "Then end with the completion marker.")
                if run_state:
                    run_state.phase("execution")
                with self.budget.phase("build-check") as ph:
                    # lean: no repo map, tight step cap -- this is a smoke test,
                    # not a re-exploration of the whole build.
                    check_summary = await self.output_orchestrator.process_execution(
                        selfcheck_task, decision_summary, history=history,
                        direct=True, lean=True)
                    ph.detail = "proved the build runs (wrote and ran a check)"
                if check_summary and check_summary.strip():
                    final_summary += (f"\n\n[build check] "
                                      f"{check_summary.strip()[:600]}")
            except Exception as e:
                logger.warning(f"Build self-check skipped: {e}")

        if not cancelled and getattr(self.config, "git_auto_commit", True) \
                and touched_files():
            import gitops
            with self.budget.phase("git") as ph:
                commit = await asyncio.to_thread(
                    gitops.commit_task, workspace, task, touched_files())
                if commit:
                    commit_sha = commit["sha"]
                    ph.detail = (f"committed {len(commit['files'])} file(s) "
                                 f"as {commit['sha']}")
                    final_summary += (f"\n\nΓÄç Committed as {commit['sha']} ΓÇö "
                                      f"`git revert {commit['sha']}`, /undo, or "
                                      f"the checkpoint list all roll it back.")
                else:
                    ph.detail = "no git repo here / nothing left to commit"

        # --- COMPLETION CHECK -------------------------------------------- #
        # Verification above answers "does what I wrote compile". This answers
        # the different, more important question: "did I do what was asked".
        # A run can compile perfectly and still have done two of the three
        # things requested, and until now the reply read as a success either
        # way. Free when the run already reported an early exit; one small
        # router-model call otherwise. It reports, it never blocks.
        try:
            from thinking.completion import check_completion
            with self.budget.phase("completion") as ph:
                report = await check_completion(
                    task=task, final_summary=final_summary,
                    touched=touched_files(), verify_note=verify_note,
                    config=self.config, budget=self.budget, cancel=self.cancel)
                ph.detail = report.status if report.checked else "skipped"
            line = report.line()
            if line:
                final_summary += f"\n\n{line}"
                completion_note = line.splitlines()[0]
        except Exception as e:
            # Never let the closing check be the thing that fails a good run.
            logger.warning(f"Completion check skipped: {e}")

        # --- WALKTHROUGH ------------------------------------------------- #
        # What actually happened, as a document: files changed, what the
        # checkers said, what a human still needs to confirm. Assembled from
        # run facts rather than asked of the model ΓÇö "did the tests pass" is
        # something this code knows and the model would be guessing at.
        try:
            from thinking import artifacts
            art = artifacts.write(
                self._active_conversation_id or "default", artifacts.WALKTHROUGH,
                "Walkthrough",
                artifacts.render_walkthrough(
                    task=task, final_summary=final_summary,
                    touched=touched_files(), verify_note=verify_note,
                    completion=completion_note, commit=commit_sha),
                task=task, status=artifacts.APPROVED)
            if art:
                final_summary += (f"\n\n≡ƒôä Walkthrough: "
                                  f"[{art.filename}](file:///"
                                  f"{art.path().replace(os.sep, '/')})")
        except Exception as e:
            logger.warning(f"Walkthrough not written: {e}")

        if run_state:
            run_state.progress(touched=touched_files())
        return final_summary

    async def _persist_turn(self, task, decision_summary, final_summary,
                            outcome, project_id, conversation_id,
                            long_term: bool = True, failure: str = "") -> None:
        """
        Write the turn to working memory and long-term memory. Best-effort.

        Bookkeeping must never turn a finished task into an error, so both
        halves swallow their own failures ΓÇö but they are separate, because the
        cheap synchronous one should still succeed when the expensive
        model-backed one cannot.

        `long_term=False` records the conversation only. Chat turns use it:
        the turn stays replayable in history, but no summariser call is made
        and the embedding index is never touched, which is what made a "hi"
        take 47 seconds on a cold process.
        """
        try:
            self.history.append(conversation_id, "user", task,
                                project_id=project_id)
            if final_summary:
                self.history.append(conversation_id, "assistant",
                                    final_summary, project_id=project_id)
        except Exception as e:
            logger.warning(f"Could not record conversation turn: {e}")

        if not long_term:
            return

        try:
            await self.record_interaction(
                task, decision_summary, final_summary, outcome=outcome,
                project_id=project_id, conversation_id=conversation_id,
                failure=failure or getattr(self.budget, "stop_reason", "") or "",
                phase=(getattr(self.budget, "failed_phase", "")
                       or getattr(self.budget, "last_phase", "") or ""))
        except BaseException as e:
            logger.warning(f"Could not record long-term memory: "
                           f"{type(e).__name__}: {e}")

    def _usage_footer(self) -> str:
        """
        The token block appended to whatever the task returns.

        Appended to the returned string rather than only logged, because the
        log lives in a terminal the GUI user never sees. `usage` is also
        attached to the object so the server can put structured numbers in the
        TASK_DONE event without re-parsing this text.
        """
        try:
            if not self.budget or not self.budget.total_calls:
                return ""
            self.last_usage = self.budget.as_dict()
            return "\n" + self.budget.report()
        except Exception as e:
            logger.debug(f"Could not render usage footer: {e}")
            return ""

    async def learn_directives(self, task: str, project_dir: str = None):
        """
        Look for standing instructions in what the user said ("from now on...",
        "never...", "always...") and persist them to AEVE_RULES.md, which
        rules_parser injects into the system prompt on every later run.

        Controlled by settings.json -> behaviour.learn_directives (default on).
        Runs after the task has already succeeded, and swallows its own errors:
        a failure here must never turn a completed task into an error.
        """
        try:
            if not getattr(self.config, "learn_directives", True):
                return []
            from memory.directive_extractor import extract_directives
            # Write to the BOUND WORKSPACE, not the process CWD. The CWD is
            # wherever the server was launched (Aeve's install dir), so learned
            # directives were saved to a file the UI and rules_parser never
            # read back ΓÇö "from now on, always run tests" was silently lost
            # (S-W4). workspace_root() is what rules_parser reads from.
            from thinking.executor import workspace_root
            store = DirectiveStore(project_dir or workspace_root())
            model = getattr(self.config, "router_model", None) or self.config.thinking_model
            ids = await extract_directives(
                [{"role": "user", "content": task}], store, model)
            if ids:
                logger.info(f"Learned {len(ids)} new standing instruction(s): {ids}")
            return ids
        except Exception as e:
            logger.warning(f"Directive learning skipped: {e}")
            return []

    async def record_interaction(self, task: str, decision_summary: str,
                                 raw_code: str, outcome: str = "done",
                                 project_id: Optional[str] = None,
                                 conversation_id: Optional[str] = None,
                                 failure: str = "", phase: str = ""):
        """
        Write the finished turn into long-term memory.

        The old record was `f"Task: {task} | Decision: {d}"` with tags scraped
        out of the task's own words. That made the retrieval corpus a pile of
        past *questions* rather than past *answers*, and gave every row the
        same `Task: ` prefix - constant tokens in every document, which pulls
        the embeddings toward a shared centroid and flattens the similarity
        range until ranking is close to arbitrary. `Task` was also the single
        most common term in the corpus and appears in a great many queries.

        Now the summary is model-written and describes what was done, the tags
        come from the same call, and `raw_content` holds the actual transcript
        rather than a second summary of it. See memory/summarizer.py.

        The transcript is REDACTED before it is summarised or stored. It is the
        one memory that persists to SQLite and a plaintext `.md` mirror, and it
        is re-injected verbatim into the context of later tasks ΓÇö so a secret a
        command printed during the run would otherwise survive on disk and
        resurface in future prompts. Redaction here closes that.
        """
        import re
        from security import redact

        raw_code = redact(raw_code or "")
        decision_summary = redact(decision_summary or "")

        # Explicit TAGS: from the execution phase still wins - it is the model
        # telling us directly, and it costs nothing to honour.
        explicit = []
        tag_match = re.search(r"TAGS:\s*(.+)", raw_code or "", re.IGNORECASE)
        if tag_match:
            explicit = [t.strip().lower()
                        for t in tag_match.group(1).split(",") if t.strip()]

        model = (getattr(self.config, "router_model", None)
                 or getattr(self.config, "thinking_model", None))
        result = await summarize_turn(task=task, decision=decision_summary,
                                      transcript=raw_code, model=model,
                                      budget=self.budget)

        summary = result["summary"]
        tags = list(dict.fromkeys(explicit + list(result["tags"])))

        # Worth recording and worth labelling: a future "try again" should be
        # able to tell an attempt from an achievement ΓÇö and WHICH kind of
        # attempt, because "the provider 400'd" and "you pressed Stop" want
        # opposite responses.
        status_tags = _OUTCOME_TAGS.get(outcome, _OUTCOME_TAGS["error"]) \
            if outcome != "done" else ()
        if status_tags:
            # Status tags go FIRST. They used to be appended and then cut by
            # the [:8] cap, so a turn with eight content tags was stored with
            # no mark of having failed at all ΓÇö indistinguishable from a
            # success in exactly the case the label exists for.
            tags = list(dict.fromkeys(list(status_tags) + tags))

            # The marker carries the reason as well as the fact. A summary
            # reading "[error during execution] ΓÇª ΓÇö stopped: litellm 400
            # INVALID_ARGUMENT" is directly useful on the next attempt;
            # "[unfinished]" alone only says something went wrong.
            where = f" during {phase}" if phase else ""
            why = f" ΓÇö stopped: {failure.strip()[:300]}" if failure else ""
            summary = f"[{outcome}{where}] {summary}{why}"

        tags = tags[:8]

        entry_id = await self.memory_pipeline.add_turn_async(
            summary=summary[:2400], tags=tags, raw_content=raw_code or "",
            project_id=project_id, conversation_id=conversation_id)
        logger.info(f"Recorded memory #{entry_id} "
                    f"({'model' if result['generated'] else 'extractive'} summary), "
                    f"tags: {tags}")
        return entry_id

def main():
    import asyncio
    import sys
    
    agent = AeveAgent()
    if len(sys.argv) > 1:
        task = " ".join(sys.argv[1:])
        result = asyncio.run(agent.process_user_request(task))
        print(result)
    else:
        print("Usage: aeve <task>")

if __name__ == "__main__":
    main()
