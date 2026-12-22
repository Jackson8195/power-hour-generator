"""The phone remote: a small hub between the tape playing on the big screen and any phones.

The player reports where it is about once a second; remotes get that and send commands back.
Nothing is stored: with no player connected there is nothing to control.
"""

import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/remote", tags=["remote"])

ACTIONS = {"play", "pause", "seek", "skip", "volume", "mute"}
STATE_FIELDS = ("render_id", "title", "time", "duration", "paused", "volume", "muted")


class Hub:
    def __init__(self) -> None:
        self.players: list[WebSocket] = []  # the last one is the one being controlled
        self.remotes: set[WebSocket] = set()
        self.state: dict | None = None

    async def _send(self, socket: WebSocket, message: dict) -> None:
        try:
            await socket.send_json(message)
        except Exception:  # the socket is going away; its own handler cleans it up
            pass

    async def tell_remotes(self) -> None:
        message = {"type": "state", **self.state} if self.state else {"type": "idle"}
        for remote in list(self.remotes):
            await self._send(remote, message)

    async def command(self, message: dict) -> None:
        action, value = message.get("action"), message.get("value")
        if action not in ACTIONS or not self.players:
            return
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
            return
        await self._send(self.players[-1], {"type": "command", "action": action, "value": value})


hub = Hub()


@router.websocket("/ws")
async def remote_ws(websocket: WebSocket, role: str = "remote"):
    await websocket.accept()
    player = role == "player"
    if player:
        hub.players.append(websocket)
    else:
        hub.remotes.add(websocket)
        await hub._send(websocket, {"type": "state", **hub.state} if hub.state else {"type": "idle"})
    try:
        while True:
            message = await websocket.receive_json()
            if not isinstance(message, dict):
                continue
            if not player:
                await hub.command(message)
            elif websocket is hub.players[-1]:
                hub.state = {k: message.get(k) for k in STATE_FIELDS}
                await hub.tell_remotes()
    except (WebSocketDisconnect, ValueError):
        pass
    finally:
        if player:
            hub.players.remove(websocket)
            if not hub.players:
                hub.state = None
                await hub.tell_remotes()
        else:
            hub.remotes.discard(websocket)
