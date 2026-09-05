
import asyncio
import logging
from typing import List, Dict, Any, Optional
from thinking.llm import acomplete
from memory.summarizer import _extractive_fallback

logger = logging.getLogger(__name__)

async def summarize_band_background(messages: List[Dict[str, Any]], model: str, config: Any = None):
    """
    Summarizes a band of elided messages in the background to preserve semantic
    context without blocking the critical path.
    """
    if not messages:
        return
        
    text_content = "\n".join(str(m.get("content", "")) for m in messages if m.get("content"))
    if not text_content.strip():
        return
        
    prompt = f"Summarize the following tool outputs and assistant reasoning. Extract key decisions and verbatim file paths/anchors:\n\n{text_content[:20000]}"
    
    try:
        # We run this detached from the main critical loop
        response = await acomplete(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            config=config,
            stream=False,
            temperature=0  # Structured/Deterministic
        )
        if response and getattr(response, "choices", None):
            summary = response.choices[0].message.content
            # We would store this summary in SQLite or memory, but for now we log it.
            logger.info(f"Background Band Summary Generated: {summary[:100]}")
            return summary
    except Exception as e:
        logger.warning(f"Background summarization failed, falling back: {e}")
        # No-block, no-raise extractive fallback
        summary, tags = _extractive_fallback("Context Band", "Elided Data", text_content)
        logger.info(f"Fallback Band Summary Generated: {summary[:100]}")
        return summary

