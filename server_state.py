import asyncio
import queue
import threading
import time
from datetime import datetime, timezone
from typing import Optional
import logging
logger = logging.getLogger(__name__)

from aeve_api import AeveAPI
from ui_types import AeveUIBridge


class _Pending:
    """One outstanding question. The answer lives HERE, not on the bridge.

    A single shared `answer_value` on the bridge was a cross-task bug: with two
    tasks (or a sub-agent) each awaiting a question, whichever `/api/answer`
    arrived last overwrote the field both waiters read, so one task could act
    on the other task's approval. Binding the answer to the pending object each
    waiter holds makes an answer reach exactly the request it was given for.
    """
    __slots__ = ("payload", "event", "answer", "loop")

    def __init__(self, payload):
        self.payload = payload
        self.event = asyncio.Event()
        self.answer = None
        self.loop = None        # loop the waiter runs on (the engine loop)


class FastAPIUIBridge(AeveUIBridge):
    def __init__(self):
        super().__init__()
        # Producers run on the dedicated engine loop while /api/question and
        # /api/answer run on FastAPI's loop. asyncio.Queue is loop-affine and
        # not safe for that crossing; a plain thread-safe queue is sufficient
        # because neither side needs to await queue capacity.
        self.question_queue = queue.SimpleQueue()
        self.current = None          # the _Pending currently shown to the UI

    async def _ask(self, payload, timeout=None):
        pending = _Pending(payload)
        # The agent runs on its own loop (see EngineRunner); remember it so the
        # HTTP handlers on the main loop can wake this waiter thread-safely.
        pending.loop = asyncio.get_running_loop()
        self.question_queue.put(pending)
        # Broadcast so the UI can render the question the moment it exists
        # instead of discovering it on the next poll.
        _server_emit("QUESTION", payload if isinstance(payload, dict) else {"question": str(payload)})
        try:
            if timeout is None:
                await pending.event.wait()
            else:
                await asyncio.wait_for(pending.event.wait(), timeout=timeout)
        finally:
            # However we leave (answer / timeout / cancel), this question is
            # dead - never leave it as `current`, or the next question jams.
            if self.current is pending:
                self.current = None
        return pending.answer

    async def ask_user_callback(self, matrix):
        data = matrix.model_dump() if hasattr(matrix, 'model_dump') else matrix
        return await self._ask(data)

    async def ask_user_string_callback(self, question: str) -> str:
        """
        Approval gate for dangerous operations.

        This used to `return "y"`, which auto-approved every rm -rf, sudo,
        git push and npm publish in the GUI - and printed the approval to a
        terminal nobody was watching. It now asks the UI through the same
        queue the trade-off questions use, and REFUSES on timeout. The safe
        default for "nobody answered" is no.
        """
        payload = {"kind": "approval", "question": question,
                   "options": ["yes", "no"]}
        try:
            answer = await self._ask(payload, timeout=300)
        except asyncio.TimeoutError:
            logger.warning("Approval request timed out; denying by default.")
            return "no"
        return answer or "no"

    async def ask_plan_callback(self, payload: dict) -> str:
        """
        Plan approval (behaviour.plan_gate). Unlike a risk approval, the safe
        default for "nobody answered" is PROCEED — the run was going to execute
        anyway before the gate existed, and an unattended deliberate task must
        not die waiting on an optional confirmation.
        """
        try:
            answer = await self._ask(payload, timeout=180)
        except asyncio.TimeoutError:
            logger.info("Plan approval timed out; proceeding with the plan.")
            return "proceed"
        return (answer or "proceed").strip()

ui_bridge = FastAPIUIBridge()

# Global AeveAPI instance initialized once
api = AeveAPI(ui_bridge=ui_bridge)


# --------------------------------------------------------------------------- #
# Live event hub + task runner
#
# The engine already writes structured events (AGENT_THINKING, TOOL_CALL,
# TOOL_RESULT, TRADE_OFF_MATRIX, ERROR) to ~/.aeve/ui_stream.jsonl. The hub
# hooks that writer so every event is ALSO fanned out to connected SSE clients
# and buffered on the running task, which is what lets the chat render live
# tool cards and replay the timeline after a page reload.
# --------------------------------------------------------------------------- #

class EventHub:
    def __init__(self):
        self.clients = set()          # asyncio.Queue per connected SSE client
        self.loop = None              # captured at startup

    def attach_loop(self, loop):
        self.loop = loop

    def subscribe(self) -> asyncio.Queue:
        q = asyncio.Queue()
        self.clients.add(q)
        return q

    def unsubscribe(self, q):
        self.clients.discard(q)

    def publish(self, event: dict):
        """Thread-safe: tool code may log from worker threads."""
        if self.loop is None:
            return
        def _fan():
            for q in list(self.clients):
                if q.qsize() < 2000:
                    q.put_nowait(event)
        try:
            self.loop.call_soon_threadsafe(_fan)
        except RuntimeError:
            pass  # loop shutting down


hub = EventHub()


class TaskState:
    """The single in-flight agent task. One at a time, by design."""
    def __init__(self):
        self.running = False
        self.finalizing = 0          # gen currently being finalized — claimed
                                     # SYNCHRONOUSLY so the engine-completion
                                     # and stop-watchdog paths cannot both run
                                     # _finalize_task for the same run (S-W2)
        self.gen = 0                 # run generation — stamps every event so a
                                     # zombie run can never pollute the next one
        self.prompt = ""
        self.started_at = 0.0
        self.project: Optional[dict] = None
        self.project_id: Optional[str] = None
        self.conversation_id: Optional[str] = None
        self.agent = None            # the agent object THIS run uses (settings
                                     # saves swap api.agent, so hold our own ref)
        self.runner = None           # this run's EngineRunner (per-run, so a
                                     # wedged old thread can't clobber a new one)
        self.events: list = []

    def snapshot(self):
        return {
            "running": self.running,
            "gen": self.gen,
            "prompt": self.prompt[:300],
            "started_at": self.started_at,
            "elapsed": round(time.time() - self.started_at, 1) if self.running else 0,
            "project_id": self.project_id,
            "conversation_id": self.conversation_id,
        }


current_task = TaskState()


class EngineRunner:
    """Runs each agent task on a DEDICATED event loop in a worker thread.

    Why not asyncio.create_task on the server loop: the engine sometimes blocks
    its loop with synchronous CPU work (embedding model loads, tree-sitter
    parses, pip bootstraps). On a shared loop that froze the entire UI — every
    request including /api/task/stop just queued behind it, which is exactly
    "the stop button does nothing". On its own loop the UI stays responsive and
    the cancel is delivered the moment the engine yields; a watchdog in
    stop_task force-finalizes the UI if the engine never does.
    """

    def __init__(self):
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.task: Optional[asyncio.Task] = None
        self.thread: Optional[threading.Thread] = None

    def start(self, coro_factory, on_done):
        """on_done(status, result) is an async fn invoked on the MAIN loop."""
        main_loop = asyncio.get_running_loop()

        def deliver(status, result):
            try:
                main_loop.call_soon_threadsafe(
                    lambda: asyncio.ensure_future(on_done(status, result)))
            except RuntimeError:
                pass    # server shutting down

        def run():
            loop = asyncio.new_event_loop()
            self.loop = loop
            asyncio.set_event_loop(loop)
            status, result = "done", None
            try:
                self.task = loop.create_task(coro_factory())
                result = loop.run_until_complete(self.task)
                if not isinstance(result, str):
                    result = str(result)
            except asyncio.CancelledError:
                status = "cancelled"
            except BaseException as e:
                logger.error(f"engine task crashed: {e}", exc_info=True)
                status, result = "error", str(e)
            finally:
                self.task = None
                try:
                    loop.run_until_complete(loop.shutdown_asyncgens())
                except Exception:
                    pass
                asyncio.set_event_loop(None)
                loop.close()
                self.loop = None
            deliver(status, result)

        self.thread = threading.Thread(target=run, daemon=True, name="aeve-engine")
        self.thread.start()

    def cancel(self):
        loop, task = self.loop, self.task
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass


def _release_question(answer: Optional[str] = None):
    """Deliver an answer to whichever question is pending, waking the waiter on
    ITS OWN loop (the engine loop) — asyncio.Event.set is not thread-safe."""
    cur = ui_bridge.current
    if cur is None:
        try:
            cur = ui_bridge.question_queue.get_nowait()
        except queue.Empty:
            pass
    if cur is None:
        return False
    if answer is not None:
        cur.answer = answer
    elif cur.answer is None:
        cur.answer = "no"
    if cur.loop is not None and cur.loop is not _safe_running_loop():
        try:
            cur.loop.call_soon_threadsafe(cur.event.set)
        except RuntimeError:
            cur.event.set()
    else:
        cur.event.set()
    ui_bridge.current = None
    return True


def _safe_running_loop():
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None

#: events that stream live but are NOT worth persisting per-message
#: (bash:stream chunks are already folded into the final TOOL_RESULT)
_EPHEMERAL = {"bash:stream"}
_MAX_SAVED_EVENTS = 500
_MAX_FIELD_CHARS = 4000


def _clip_payload(value):
    """Bound persisted event size; huge write_file contents stay reviewable
    but cannot balloon conversations.json."""
    if isinstance(value, str):
        if len(value) > _MAX_FIELD_CHARS:
            return value[:_MAX_FIELD_CHARS // 2] + "\n…[truncated]…\n" + value[-_MAX_FIELD_CHARS // 2:]
        return value
    if isinstance(value, dict):
        return {k: _clip_payload(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clip_payload(v) for v in value[:100]]
    return value


def _server_emit(event_type: str, payload: dict):
    """Emit through the same hooked writer the engine uses, so server-side
    events (TASK_*, QUESTION) reach the jsonl, the SSE clients and the
    per-task buffer through one code path."""
    try:
        from memory.ui_stream import stream_logger
        stream_logger._write_event(event_type, payload)
    except Exception as e:
        logger.warning(f"emit {event_type} failed: {e}")


def _install_stream_hook():
    from memory.ui_stream import stream_logger
    if getattr(stream_logger, "_aeve_hub_hooked", False):
        return
    original = stream_logger._write_event

    def hooked(event_type: str, payload: dict):
        try:
            original(event_type, payload)
        except Exception:
            pass  # a full disk must not kill the run
        event = {
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "type": event_type,
            "gen": current_task.gen,
            "payload": payload,
            "conversation_id": current_task.conversation_id,
            "project_id": current_task.project_id,
        }
        is_stream_chunk = (event_type in ("ASSISTANT_DELTA", "ASSISTANT_STREAM_END")
                           or (event_type == "TOOL_CALL"
                               and isinstance(payload, dict)
                               and payload.get("tool_name") in _EPHEMERAL))
        if current_task.running and not is_stream_chunk \
                and len(current_task.events) < _MAX_SAVED_EVENTS:
            current_task.events.append({**event, "payload": _clip_payload(payload)})
        hub.publish(event)

    stream_logger._write_event = hooked
    stream_logger._aeve_hub_hooked = True


_install_stream_hook()
