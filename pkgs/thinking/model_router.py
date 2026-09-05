"""
Which model handles which call.

`router`, `thinking` and `flagship` have existed in config since the beginning;
every call used `thinking_model` and `flagship_model` was never read at all.
The tiers only pay off if something routes to them, which is what this does.

The editor tier is unusually cheap in this architecture: aider's architect/editor
split resends the whole file to the second model, which is why it is off by
default there. Here the editor sees a ~600-token bundle, so the split costs
little and the mechanical work of writing a SEARCH/REPLACE block does not need
the strongest model.
"""
from typing import Optional


ROUTER = "router"          # cheap, high volume, quality barely matters
THINKING = "thinking"      # research, diagnosis, planning
EDITOR = "editor"          # described change -> SEARCH/REPLACE block
FLAGSHIP = "flagship"      # reserved for the hardest calls


#: which tier each internal job belongs to
JOB_TIER = {
    "directive_extraction": ROUTER,
    "memory_selection": ROUTER,
    "summarize_output": ROUTER,
    "commit_message": ROUTER,
    "research": THINKING,
    "tradeoff": THINKING,
    "execution": THINKING,
    "edit": EDITOR,
}


def model_for(config, job: str = "research") -> str:
    """Resolve a job to a concrete model string, falling back sensibly."""
    tier = JOB_TIER.get(job, THINKING)
    thinking = getattr(config, "thinking_model", "") or ""
    candidates = {
        ROUTER: getattr(config, "router_model", "") or thinking,
        THINKING: thinking,
        EDITOR: (getattr(config, "editor_model", "") or thinking),
        FLAGSHIP: (getattr(config, "flagship_model", "") or thinking),
    }
    return candidates.get(tier) or thinking
