import pytest
import asyncio
from unittest.mock import MagicMock, AsyncMock
from thinking.orchestrator import ThinkingOrchestrator
from thinking.tradeoff import TradeOffMatrix, TradeOffOption

def test_hitl_pause_on_ambiguous_matrix():
    # Mock a callback that automatically returns option 4
    mock_callback = AsyncMock(return_value="User typed option 4: I want to use Redis.")
    
    orchestrator = ThinkingOrchestrator(ask_user_callback=mock_callback)
    
    # Create a mock matrix that is explicitly ambiguous
    ambiguous_matrix = TradeOffMatrix(
        scratchpad="reasoning",
        intent_deduction="Legacy loop to handle old ints.",
        problem_statement="Too slow.",
        options=[
            TradeOffOption(title="Delete loop", pros=["Fast"], cons=["Crash"], risk_level="High"),
            TradeOffOption(title="Keep loop", pros=["Safe"], cons=["Slow"], risk_level="Low"),
            TradeOffOption(title="Hybrid", pros=["Fast"], cons=["Memory"], risk_level="Medium")
        ],
        is_ambiguous=True,
        recommended_option_index=-1
    )
    
    # We monkeypatch the generate_tradeoff_matrix function to just return our mock
    import thinking.orchestrator as orch
    orch.generate_tradeoff_matrix = AsyncMock(return_value=ambiguous_matrix)
    
    # ReAct loop has litellm call, we must mock acompletion so it doesn't do a real network call
    import litellm
    mock_response = MagicMock()
    mock_response.choices = [MagicMock(message=MagicMock(tool_calls=None, content="done"))]
    litellm.acompletion = AsyncMock(return_value=mock_response)
    
    result = asyncio.run(orchestrator.process_task("Fix the bottleneck", "Memory Context"))
    
    # The orchestrator MUST have paused and called the human user since is_ambiguous was True
    mock_callback.assert_called_once_with(ambiguous_matrix)
    assert result.decision_summary == "User typed option 4: I want to use Redis."
    assert result.matrix == ambiguous_matrix

def test_autonomous_execution_on_clear_matrix():
    mock_callback = AsyncMock()
    orchestrator = ThinkingOrchestrator(ask_user_callback=mock_callback)
    
    clear_matrix = TradeOffMatrix(
        scratchpad="reasoning",
        intent_deduction="Just a typo.",
        problem_statement="Syntax error.",
        options=[
            TradeOffOption(title="Fix typo", pros=["Works"], cons=["None"], risk_level="Low"),
            TradeOffOption(title="Rewrite file", pros=["None"], cons=["Risk"], risk_level="High"),
            TradeOffOption(title="Ignore", pros=["None"], cons=["Broken"], risk_level="High")
        ],
        is_ambiguous=False,
        recommended_option_index=0
    )
    
    import thinking.orchestrator as orch
    orch.generate_tradeoff_matrix = AsyncMock(return_value=clear_matrix)
    
    # Mock litellm acompletion
    import litellm
    mock_response = MagicMock()
    mock_response.choices = [MagicMock(message=MagicMock(tool_calls=None, content="done"))]
    litellm.acompletion = AsyncMock(return_value=mock_response)
    
    result = asyncio.run(orchestrator.process_task("Fix syntax error", "Memory Context"))
    
    # Should NOT have asked the human
    mock_callback.assert_not_called()
    assert result.decision_summary == "Selected Option 1: Fix typo"
    assert result.chosen_option_index == 0
