"""LLM de teste com respostas roteirizadas (sem chamadas de rede)."""

from __future__ import annotations

from collections import deque
from typing import Any, AsyncGenerator

from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types


class MockLlm(BaseLlm):
    """Devolve respostas pré-escritas em ordem de chamada."""

    model: str = "mock-llm"
    _respostas: deque[Any]

    def __init__(self, respostas: list[Any] | None = None, **data: Any):
        super().__init__(**data)
        self._respostas = deque(respostas or [])

    def programar(self, *respostas: Any) -> None:
        self._respostas.extend(respostas)

    @classmethod
    def supported_models(cls) -> list[str]:
        return [r"mock.*"]

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        if not self._respostas:
            yield LlmResponse(
                content=types.Content(
                    role="model", parts=[types.Part(text="")]
                )
            )
            return
        item = self._respostas.popleft()
        if isinstance(item, LlmResponse):
            yield item
            return
        if isinstance(item, str):
            yield LlmResponse(
                content=types.Content(
                    role="model", parts=[types.Part(text=item)]
                )
            )
            return
        if callable(item):
            item = item(llm_request)
            if isinstance(item, LlmResponse):
                yield item
                return
        if isinstance(item, types.Part):
            parts = [item]
        elif isinstance(item, types.Content):
            yield LlmResponse(content=item)
            return
        else:
            parts = list(item)
        yield LlmResponse(content=types.Content(role="model", parts=parts))


def texto(valor: str) -> types.Part:
    return types.Part(text=valor)


def chamar(ferramenta: str, **args: Any) -> types.Part:
    return types.Part(
        function_call=types.FunctionCall(name=ferramenta, args=args)
    )


def transferir(alvo: str) -> types.Part:
    return chamar("transfer_to_agent", agent_name=alvo)
