import instructor
import litellm
from pydantic import BaseModel, Field
from typing import List
from memory.logger import get_logger
from config import ModelConfig, DEFAULT_CONFIG

logger = get_logger(__name__)

# A hardcoded allow-list of exact model ids goes stale the week it is written,
# and this one had: it listed nothing newer than gpt-4-turbo, so the "unsupported
# model" warning fired on every single run under the configured defaults.
#
# What actually matters for this module is whether the provider can return
# structured output natively. Everything else falls back to instructor's JSON
# mode, which works everywhere, so the check is a capability lookup by family
# rather than an inventory of names.
SUPPORTED_FAMILIES = ("gpt-", "o1", "o3", "claude-", "gemini", "deepseek",
                      "qwen", "mistral", "llama", "command", "grok")


def is_supported(model_name: str) -> bool:
    m = (model_name or "").split("/")[-1].lower()
    return any(m.startswith(f) for f in SUPPORTED_FAMILIES)

class TradeOffOption(BaseModel):
    title: str = Field(description="A short, descriptive title for this architectural approach.")
    pros: List[str] = Field(description="List of benefits for this approach.")
    cons: List[str] = Field(description="List of drawbacks for this approach.")
    risk_level: str = Field(description="Low, Medium, or High risk of introducing bugs or technical debt.")

class TradeOffMatrix(BaseModel):
    scratchpad: str = Field(description="Your internal reasoning space. Execute your holistic-weighted-decomposition, multi-level Chesterton's Fence, and macro/micro coupling analysis here BEFORE finalizing the options below.")
    intent_deduction: str = Field(description="Deduce why the existing code was originally written this way (Chesterton's Fence).")
    problem_statement: str = Field(description="What is the actual root cause or bottleneck we are solving?")
    options: List[TradeOffOption] = Field(
        description="1 to 4 distinct approaches. Use a single option when the "
                    "task has only one sensible implementation; do not invent "
                    "alternatives to fill space.",
        min_length=1,
        max_length=4
    )
    is_ambiguous: bool = Field(description="Set to True if the best option is a tie or depends heavily on unknown business logic.")
    recommended_option_index: int = Field(ge=-1, le=3, description="0, 1, or 2 representing the best option if it's not ambiguous. -1 if ambiguous.")


def _record(budget, model: str, completion) -> None:
    """
    Bill an Instructor call to the run budget.

    Instructor hands back the Pydantic model, not the provider response, so this
    call was invisible to accounting even though it re-sends the whole research
    transcript. `create_with_completion` (when the installed Instructor exposes
    it) returns the raw response too, which is the only place the usage block
    survives.
    """
    if budget is None or completion is None:
        return
    try:
        budget.record(model, completion, phase="tradeoff")
    except Exception as e:                       # accounting never breaks a run
        logger.debug(f"Could not record trade-off usage: {e}")


async def generate_tradeoff_matrix(messages: list,
                                   config: ModelConfig = DEFAULT_CONFIG,
                                   budget=None) -> TradeOffMatrix:
    """
    Force the LLM to emit a strict TradeOffMatrix over the full conversation.

    `budget` is accepted (the orchestrator passes it) and best-effort billed.
    The call also falls back across the configured models on a rate-limit or
    transient error, so an exhausted provider does not hard-fail the whole
    deliberate-task pipeline ΓÇö the same resilience the plain completions get.
    """
    from thinking.llm import ordered_models, classify_failure

    model_name = config.thinking_model
    if not is_supported(model_name):
        logger.info(f"Model '{model_name}' is from an unrecognised family; "
                    f"falling back to instructor's JSON mode for structured output.")

    logger.info(f"Generating Trade-Off Matrix using {model_name}...")

    # Patch litellm with Instructor to return Pydantic models.
    client = instructor.from_litellm(litellm.acompletion)
    create_with_completion = getattr(
        client.chat.completions, "create_with_completion", None)

    models = ordered_models(model_name, config)
    last_exc = None
    for i, m in enumerate(models):
        try:
            if create_with_completion is not None:
                # returns the raw provider response too, so usage can be billed
                matrix, completion = await create_with_completion(
                    model=m,
                    response_model=TradeOffMatrix,
                    messages=messages,
                    temperature=0.2,
                    drop_params=True,   # instructor forwards this to litellm so the
                                        # temperature is dropped for models that reject it
                )
                _record(budget, m, completion)
            else:
                matrix = await client.chat.completions.create(
                    model=m,
                    response_model=TradeOffMatrix,
                    messages=messages,
                    temperature=0.2,
                    drop_params=True,
                )
                _record(budget, m, getattr(matrix, "_raw_response", None))
            if m != model_name:
                logger.info(f"Trade-off fallback: '{model_name}' unavailable, used '{m}'.")
            logger.info("Successfully generated Trade-Off Matrix.")
            return matrix
        except Exception as e:
            last_exc = e
            kind = classify_failure(m, e)
            if kind in ("rate_limit", "transient") and i < len(models) - 1:
                logger.warning(f"Trade-off model '{m}' {kind}; falling back.")
                continue
            logger.error(f"Failed to generate Trade-Off Matrix: {e}")
            raise
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("no model available for trade-off generation")
        logger.debug(f"Could not record trade-off usage: {e}")


async def generate_tradeoff_matrix(messages: list,
                                   config: ModelConfig = DEFAULT_CONFIG,
                                   budget=None) -> TradeOffMatrix:
    """
    Force the LLM to emit a strict TradeOffMatrix over the full conversation.

    `budget` is accepted (the orchestrator passes it) and best-effort billed.
    The call also falls back across the configured models on a rate-limit or
    transient error, so an exhausted provider does not hard-fail the whole
    deliberate-task pipeline — the same resilience the plain completions get.
    """
    from thinking.llm import ordered_models, classify_failure

    model_name = config.thinking_model
    if not is_supported(model_name):
        logger.info(f"Model '{model_name}' is from an unrecognised family; "
                    f"falling back to instructor's JSON mode for structured output.")

    logger.info(f"Generating Trade-Off Matrix using {model_name}...")

    # Patch litellm with Instructor to return Pydantic models.
    client = instructor.from_litellm(litellm.acompletion)
    create_with_completion = getattr(
        client.chat.completions, "create_with_completion", None)

    models = ordered_models(model_name, config)
    last_exc = None
    for i, m in enumerate(models):
        try:
            if create_with_completion is not None:
                # returns the raw provider response too, so usage can be billed
                matrix, completion = await create_with_completion(
                    model=m,
                    response_model=TradeOffMatrix,
                    messages=messages,
                    temperature=0.2,
                    drop_params=True,   # instructor forwards this to litellm so the
                                        # temperature is dropped for models that reject it
                )
                _record(budget, m, completion)
            else:
                matrix = await client.chat.completions.create(
                    model=m,
                    response_model=TradeOffMatrix,
                    messages=messages,
                    temperature=0.2,
                    drop_params=True,
                )
                _record(budget, m, getattr(matrix, "_raw_response", None))
            if m != model_name:
                logger.info(f"Trade-off fallback: '{model_name}' unavailable, used '{m}'.")
            logger.info("Successfully generated Trade-Off Matrix.")
            return matrix
        except Exception as e:
            last_exc = e
            kind = classify_failure(m, e)
            if kind in ("rate_limit", "transient") and i < len(models) - 1:
                logger.warning(f"Trade-off model '{m}' {kind}; falling back.")
                continue
            logger.error(f"Failed to generate Trade-Off Matrix: {e}")
            raise
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("no model available for trade-off generation")
