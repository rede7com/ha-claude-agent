"""Minimal async client for the Home Assistant Core API, reached through the
Supervisor's internal proxy (http://supervisor/core) using SUPERVISOR_TOKEN.

Used by addons with `homeassistant_api: true` in config.yaml — no manual
long-lived token needed, Supervisor injects SUPERVISOR_TOKEN at start.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator, Callable
from typing import Any

import aiohttp
import websockets

_LOGGER = logging.getLogger("ha_client")

CORE_REST_BASE = "http://supervisor/core/api"
CORE_WS_URL = "ws://supervisor/core/websocket"


class HAClient:
    def __init__(self, token: str | None = None) -> None:
        self.token = token or os.environ["SUPERVISOR_TOKEN"]
        self._session: aiohttp.ClientSession | None = None
        self._ws: websockets.WebSocketClientProtocol | None = None
        self._msg_id = 0

    async def __aenter__(self) -> "HAClient":
        self._session = aiohttp.ClientSession(
            headers={"Authorization": f"Bearer {self.token}"}
        )
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._ws is not None:
            await self._ws.close()
        if self._session is not None:
            await self._session.close()

    # ------------------------------------------------------------------
    # REST
    # ------------------------------------------------------------------
    async def get_states(self, entity_ids: list[str] | None = None) -> list[dict]:
        assert self._session is not None
        async with self._session.get(f"{CORE_REST_BASE}/states") as resp:
            resp.raise_for_status()
            states = await resp.json()
        if entity_ids:
            wanted = set(entity_ids)
            states = [s for s in states if s["entity_id"] in wanted]
        return states

    async def call_service(
        self,
        domain: str,
        service: str,
        entity_id: str | None = None,
        data: dict | None = None,
    ) -> Any:
        assert self._session is not None
        payload = dict(data or {})
        if entity_id:
            payload["entity_id"] = entity_id
        url = f"{CORE_REST_BASE}/services/{domain}/{service}"
        async with self._session.post(url, json=payload) as resp:
            resp.raise_for_status()
            return await resp.json()

    async def create_notification(self, title: str, message: str) -> None:
        await self.call_service(
            "persistent_notification",
            "create",
            data={"title": title, "message": message},
        )

    # ------------------------------------------------------------------
    # WebSocket (event stream)
    # ------------------------------------------------------------------
    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    async def _ws_connect(self) -> None:
        self._ws = await websockets.connect(CORE_WS_URL, max_size=None)
        hello = json.loads(await self._ws.recv())
        assert hello["type"] == "auth_required", hello
        await self._ws.send(json.dumps({"type": "auth", "access_token": self.token}))
        auth_result = json.loads(await self._ws.recv())
        if auth_result["type"] != "auth_ok":
            raise RuntimeError(f"HA websocket auth failed: {auth_result}")
        _LOGGER.info("Autenticado no websocket do Home Assistant Core")

    async def subscribe_state_changed(self) -> AsyncIterator[dict]:
        """Yield state_changed events forever, reconnecting on drop."""
        while True:
            try:
                if self._ws is None or self._ws.closed:
                    await self._ws_connect()
                    sub_id = self._next_id()
                    await self._ws.send(
                        json.dumps(
                            {
                                "id": sub_id,
                                "type": "subscribe_events",
                                "event_type": "state_changed",
                            }
                        )
                    )
                    ack = json.loads(await self._ws.recv())
                    if not ack.get("success", False):
                        raise RuntimeError(f"subscribe_events failed: {ack}")

                raw = await self._ws.recv()
                msg = json.loads(raw)
                if msg.get("type") == "event":
                    yield msg["event"]["data"]
            except (websockets.ConnectionClosed, OSError) as err:
                _LOGGER.warning("Websocket caiu (%s), reconectando em 5s...", err)
                self._ws = None
                await asyncio.sleep(5)
