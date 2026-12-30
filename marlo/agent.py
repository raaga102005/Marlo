"""What both of Marlo's AI agents share: the Investigator (block 8) and the payment follow-up (block 11).

An agent decides by itself what to look up, at most five times, through the read-only tools of an MCP server. Then it
gives one answer, by calling `answer`. What that answer may say, and whether it is believed, is each agent's own business.
"""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal

from mcp import Client, MCPError

from marlo.reader import LONGEST_PAUSE, PAUSES, _TryAgain, call_gemini, model_and_prices, tokens
from marlo.records import RecordsUnavailable

MOST_LOOKUPS = 5
ANSWER = "answer"
SECONDS = 30  # for one lookup


class AgentFailed(Exception):
    """No usable answer. A person goes on without one."""


@dataclass(frozen=True)
class Turn:
    """What the AI sent back: every step, to be sent again with the next question, and what it cost."""
    steps: tuple[dict, ...]
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def calls(self) -> list[dict]:
        return [s for s in self.steps if s["type"] == "function_call"]


def gemini(instructions: str) -> Callable[[str, list[dict], list[dict], list[str] | None], Turn]:
    def ask(model: str, steps: list[dict], tools: list[dict], only: list[str] | None) -> Turn:
        """The next turn of the agent. `only` names the tools it may use now, or None for all."""
        choice = {"allowed_tools": {"mode": "any", "tools": only}} if only else "any"
        reply = call_gemini(
            model=model, system_instruction=instructions, input=steps, tools=tools,
            generation_config={"thinking_level": "low", "max_output_tokens": 8000, "tool_choice": choice})
        # Thoughts go back exactly as they came, as the API asks when it stores nothing.
        return Turn(tuple(s.model_dump(mode="json", exclude_none=True, by_alias=True) for s in reply.steps or ()),
                    *tokens(reply))
    return ask


class Lookups:
    """The records over MCP, for an agent and for the code that checks it.."""

    def __init__(self, client: Client, names: tuple[str, ...]):
        self._client, self._names = client, names
        self.done: list[str] = []  # what the agent looked up

    async def tools(self) -> list[dict]:
        offered = {t.name: t for t in (await self._client.list_tools()).tools}
        if missing := set(self._names) - set(offered):
            raise RecordsUnavailable(f"The records server does not offer {', '.join(sorted(missing))}")
        return [{"type": "function", "name": name, "description": offered[name].description or "",
                 "parameters": offered[name].input_schema} for name in self._names]

    async def ask(self, name: str, **values) -> dict:
        reply = await self._client.call_tool(name, values, read_timeout_seconds=SECONDS)
        if reply.is_error:
            return {"error": " ".join(getattr(c, "text", "") for c in reply.content)}
        answer = reply.structured_content
        if not isinstance(answer, dict):
            raise RecordsUnavailable(f"{name} gave no usable answer")
        if "unavailable" in answer:
            raise RecordsUnavailable(answer["unavailable"])
        return answer

    def refused(self, name: str, values: dict) -> str | None:
        """Why the agent may not look this up, beyond the tools it has."""

    def saw(self, name: str, values: dict, answer: dict) -> None:
        """Called with every answer the agent gets."""

    async def for_agent(self, call: dict) -> dict:
        """Run one lookup the agent asked for, if it may. A refusal counts as a lookup too."""
        name, values = call["name"], call.get("arguments") or {}
        if len(self.done) >= MOST_LOOKUPS:
            return {"error": f"No lookups left. Call {ANSWER} now."}
        self.done.append(f"{name}({', '.join(str(v) for v in values.values())})"[:200])
        if name not in self._names:
            return {"error": f"There is no tool {name}."}
        if why := self.refused(name, values):
            return {"error": why}
        answer = await self.ask(name, **values)
        self.saw(name, values, answer)
        return answer


class Agent:
    def __init__(self, model: str | None, ask: Callable[..., Turn], answer_tool: dict, usable: Callable[[object], dict],
                 sleep: Callable[[float], None] = time.sleep):
        """`usable` returns the answer if it has the right shape, else raises _TryAgain."""
        self._model, *self._prices = model_and_prices(model)
        self._ask, self._answer_tool, self._usable, self._sleep = ask, answer_tool, usable, sleep
        self.cost = Decimal(0)

    def _turn(self, steps: list[dict], tools: list[dict], only: list[str] | None) -> tuple[Turn, dict | None]:
        """The agent's next move, and its answer if this was one. Three tries, as in the Reader."""
        why = None
        for pause in (*PAUSES, None):
            try:
                move = self._ask(self._model, steps, tools, only)
                self.cost += (move.input_tokens * self._prices[0] + move.output_tokens * self._prices[1]) / 1_000_000
                if not move.calls:
                    raise _TryAgain("the AI neither looked anything up nor answered")
                answers = [c for c in move.calls if c["name"] == ANSWER]
                return move, self._usable(answers[0].get("arguments")) if answers else None
            except _TryAgain as e:
                why = e
                if pause is not None:
                    self._sleep(min(max(pause, e.pause), LONGEST_PAUSE))
        raise AgentFailed(str(why)) from why

    async def answer(self, case: str, looked: Lookups) -> dict:
        """Let it look things up until it answers."""
        tools = [*await looked.tools(), self._answer_tool]
        steps = [{"type": "user_input", "content": [{"type": "text", "text": case}]}]
        while True:  # ends: every turn without an answer uses up at least one lookup
            last = len(looked.done) >= MOST_LOOKUPS
            move, answer = self._turn(steps, tools, [ANSWER] if last else None)
            if answer is not None:
                return answer
            if last:
                raise AgentFailed("The AI gave no answer after its last lookup")
            steps += move.steps
            for call in move.calls:
                found = await looked.for_agent(call)
                steps.append({"type": "function_result", "call_id": call["id"], "name": call["name"],
                              "result": [{"type": "text", "text": json.dumps(found, ensure_ascii=False)}]})


def run(work: Awaitable):
    """Do the agent's work, and name what went wrong plainly."""
    try:
        return asyncio.run(work)
    except BaseExceptionGroup as group:  # the MCP client wraps what went wrong inside it
        raise _first(group) from group
    except (MCPError, OSError) as e:
        raise RecordsUnavailable(f"The records server did not answer: {e}") from e


def _first(error: BaseException) -> BaseException:
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    if isinstance(error, (MCPError, OSError)):
        return RecordsUnavailable(f"The records server did not answer: {error}")
    return error
