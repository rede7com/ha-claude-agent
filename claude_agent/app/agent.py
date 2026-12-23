"""Claude Autonomous Agent for Home Assistant.

Watches state_changed events for a configurable set of entities (or, by
default, any binary_sensor that turns "problem-like"), batches what happened
over `POLL_INTERVAL` seconds, and hands the batch to Claude with a small set
of tools (read states, call a service, notify a human). Service calls are
no-ops unless `allow_service_calls` is enabled in the add-on options — by
default the agent can only observe and notify.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from datetime import datetime, timezone
from typing import Any

from anthropic import Anthropic
from ha_client import HAClient

LOG_LEVEL = os.environ.get("LOG_LEVEL", "info").upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    stream=sys.stdout,
)
_LOGGER = logging.getLogger("agent")

MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5")
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "60"))
NOTIFY_SERVICE = os.environ.get("NOTIFY_SERVICE", "").strip()
ALLOW_SERVICE_CALLS = os.environ.get("ALLOW_SERVICE_CALLS", "false").lower() == "true"
WATCH_ENTITIES = [e for e in os.environ.get("WATCH_ENTITIES", "").split(",") if e]

DEFAULT_PROBLEM_DEVICE_CLASSES = {
    "problem",
    "connectivity",
    "safety",
    "gas",
    "smoke",
    "moisture",
}

TOOLS = [
    {
        "name": "get_states",
        "description": "Read the current state and attributes of one or more Home Assistant entities.",
        "input_schema": {
            "type": "object",
            "properties": {
                "entity_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Entity IDs to read, e.g. ['sensor.mikrotik_hex_s_cpu_load']",
                }
            },
            "required": ["entity_ids"],
        },
    },
    {
        "name": "call_service",
        "description": (
            "Call a Home Assistant service (e.g. domain='switch', service='turn_off'). "
            "Blocked unless the add-on's 'allow_service_calls' option is enabled — "
            "in that case it only reports what WOULD happen."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string"},
                "service": {"type": "string"},
                "entity_id": {"type": "string"},
                "data": {"type": "object"},
            },
            "required": ["domain", "service"],
        },
    },
    {
        "name": "notify",
        "description": "Send a notification to the household about something noteworthy or that needs human attention.",
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "message": {"type": "string"},
            },
            "required": ["title", "message"],
        },
    },
]

SYSTEM_PROMPT = """Você é um agente autônomo de monitoramento para uma instalação Home Assistant residencial.

Você recebe periodicamente um lote de eventos state_changed que ocorreram nos últimos minutos.
Sua tarefa: analisar se algo requer atenção ou ação, e agir com moderação.

Regras:
- Só chame call_service se a ação for claramente segura, reversível e óbvia a partir do contexto
  (ex.: reconectar algo que caiu sozinho não é sua alçada; avisar humano é sempre seguro).
- Prefira SEMPRE notify() a call_service() quando houver qualquer dúvida.
- Use get_states() para checar contexto adicional antes de decidir, se precisar.
- Se nada relevante aconteceu no lote, não faça nada e não chame nenhuma ferramenta.
- Seja conciso nas notificações: título curto, mensagem objetiva, em português.
"""


class Agent:
    def __init__(self) -> None:
        self.anthropic = Anthropic()  # reads ANTHROPIC_API_KEY from env
        self.ha: HAClient | None = None
        self._buffer: list[dict[str, Any]] = []
        self._lock = asyncio.Lock()

    def _relevant(self, data: dict[str, Any]) -> bool:
        entity_id = data.get("entity_id", "")
        new_state = data.get("new_state") or {}
        old_state = data.get("old_state") or {}

        if WATCH_ENTITIES:
            return entity_id in WATCH_ENTITIES

        if entity_id.startswith("binary_sensor."):
            device_class = new_state.get("attributes", {}).get("device_class")
            if device_class in DEFAULT_PROBLEM_DEVICE_CLASSES:
                if new_state.get("state") == "on" and old_state.get("state") != "on":
                    return True
        if entity_id.startswith("update.") and new_state.get("state") == "on":
            return True
        if new_state.get("state") == "unavailable" and old_state.get("state") not in (
            "unavailable",
            None,
        ):
            return True
        return False

    async def _consume_events(self) -> None:
        assert self.ha is not None
        async for data in self.ha.subscribe_state_changed():
            if not self._relevant(data):
                continue
            async with self._lock:
                self._buffer.append(
                    {
                        "time": datetime.now(timezone.utc).isoformat(),
                        "entity_id": data.get("entity_id"),
                        "old_state": (data.get("old_state") or {}).get("state"),
                        "new_state": (data.get("new_state") or {}).get("state"),
                        "attributes": (data.get("new_state") or {}).get(
                            "attributes", {}
                        ),
                    }
                )
            _LOGGER.debug("Evento relevante enfileirado: %s", data.get("entity_id"))

    async def _run_tool(self, name: str, tool_input: dict[str, Any]) -> str:
        assert self.ha is not None
        if name == "get_states":
            states = await self.ha.get_states(tool_input.get("entity_ids"))
            return str(states)

        if name == "call_service":
            if not ALLOW_SERVICE_CALLS:
                return (
                    "BLOQUEADO: allow_service_calls está desativado nas opções do "
                    "add-on. Ação NÃO executada — descreva a ação recomendada na "
                    "notificação em vez de tentar executá-la."
                )
            try:
                result = await self.ha.call_service(
                    tool_input["domain"],
                    tool_input["service"],
                    entity_id=tool_input.get("entity_id"),
                    data=tool_input.get("data"),
                )
                _LOGGER.info(
                    "Executado %s.%s em %s",
                    tool_input["domain"],
                    tool_input["service"],
                    tool_input.get("entity_id"),
                )
                return f"OK: {result}"
            except Exception as err:  # noqa: BLE001
                _LOGGER.exception("Falha ao chamar servico")
                return f"ERRO: {err}"

        if name == "notify":
            title = tool_input.get("title", "Claude Agent")
            message = tool_input.get("message", "")
            await self.ha.create_notification(title, message)
            if NOTIFY_SERVICE:
                domain, _, service = NOTIFY_SERVICE.partition(".")
                if domain and service:
                    try:
                        await self.ha.call_service(
                            domain, service, data={"title": title, "message": message}
                        )
                    except Exception:  # noqa: BLE001
                        _LOGGER.exception(
                            "Falha ao notificar via %s", NOTIFY_SERVICE
                        )
            _LOGGER.info("Notificacao enviada: %s", title)
            return "notificado"

        return f"ferramenta desconhecida: {name}"

    async def _process_batch(self, batch: list[dict[str, Any]]) -> None:
        _LOGGER.info("Processando lote de %d evento(s) com Claude...", len(batch))
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": (
                    "Eventos recentes (state_changed) da casa:\n\n" + str(batch)
                ),
            }
        ]

        for _ in range(6):  # hard cap on tool-use round-trips per batch
            response = self.anthropic.messages.create(
                model=MODEL,
                max_tokens=16000,  # inclui o raciocínio do modelo
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                messages=messages,
            )
            messages.append({"role": "assistant", "content": response.content})

            tool_uses = [b for b in response.content if b.type == "tool_use"]
            if not tool_uses:
                for block in response.content:
                    if block.type == "text" and block.text.strip():
                        _LOGGER.info("Claude: %s", block.text.strip())
                break

            tool_results = []
            for block in tool_uses:
                result = await self._run_tool(block.name, block.input)
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": result,
                    }
                )
            messages.append({"role": "user", "content": tool_results})

    async def run(self) -> None:
        async with HAClient() as ha:
            self.ha = ha
            consumer = asyncio.create_task(self._consume_events())
            _LOGGER.info(
                "Agente pronto. watch_entities=%s allow_service_calls=%s poll_interval=%ss",
                WATCH_ENTITIES or "(padrao: binary_sensor de problema)",
                ALLOW_SERVICE_CALLS,
                POLL_INTERVAL,
            )
            try:
                while True:
                    await asyncio.sleep(POLL_INTERVAL)
                    async with self._lock:
                        batch, self._buffer = self._buffer, []
                    if batch:
                        await self._process_batch(batch)
            finally:
                consumer.cancel()


def main() -> None:
    asyncio.run(Agent().run())


if __name__ == "__main__":
    main()
