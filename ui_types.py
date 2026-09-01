from abc import ABC, abstractmethod
from typing import Awaitable
from thinking.tradeoff import TradeOffMatrix

class AeveUIBridge(ABC):
    """
    Abstract Base Class defining the required UI hooks for Aeve.
    When building the Flet (or any) frontend, inherit from this class 
    and pass it to AeveAPI to handle interactive human-in-the-loop prompts.
    """
    
    @abstractmethod
    async def ask_user_callback(self, matrix: TradeOffMatrix) -> str:
        """
        Triggered when Aeve encounters an ambiguous architectural decision 
        and generates a TradeOffMatrix. 
        The UI should render the options and return the user's choice as a string.
        """
        pass

    @abstractmethod
    async def ask_user_string_callback(self, question: str) -> str:
        """
        Triggered for dangerous terminal execution approvals (e.g. `rm -rf`)
        or simple boolean/string questions.
        The UI should render a simple modal and return the user's string answer.
        """
        pass

    async def ask_plan_callback(self, payload: dict) -> str:
        """
        Plan approval before execution (behaviour.plan_gate). `payload` carries
        {kind: "plan", question, context (the chosen approach), options}.

        Return "proceed" to execute, "cancel" to stop, or any other text as an
        ADJUSTMENT the execution phase must honour. The default proceeds — a
        headless embedding without a UI keeps the old always-execute behaviour,
        and an unanswered plan question must never kill an unattended run.
        """
        return "proceed"
