"""ConversationRelay WebSocket hotline for Vercel Functions (echo backend).

Protocol reference (verified 2026-12-06):
https://www.twilio.com/docs/voice/conversationrelay/websocket-messages

Inbound: setup, prompt, dtmf, interrupt, info, error.
Outbound: text, play, sendDigits, language, config, hints, end.

Conversation Relay performs speech-to-text and text-to-speech itself; this
server only exchanges JSON text frames. Backend is a deterministic echo agent
so the transport can be tested without any paid service.
"""
import json
import os

import fastapi

DEFAULT_GREETING = "Thanks for calling. How can I help you today?"

app = fastapi.FastAPI()


class EchoBackend:
    """Deterministic offline backend. Swap for an LLM-backed implementation later."""

    def greeting(self) -> str:
        return DEFAULT_GREETING

    def reply(self, utterance: str) -> str:
        return f"You said: {utterance}"


class CallSession:
    def __init__(self, websocket, backend):
        self.websocket = websocket
        self.backend = backend
        self.call_sid = None
        self.custom_parameters = {}

    async def send(self, payload):
        await self.websocket.send_text(json.dumps(payload))

    async def send_text(self, token, last=True):
        await self.send({"type": "text", "token": token, "last": last})

    async def handle_setup(self, msg):
        self.call_sid = msg.get("callSid")
        self.custom_parameters = dict(msg.get("customParameters") or {})
        await self.send_text(self.backend.greeting())

    async def handle_prompt(self, msg):
        if not msg.get("last"):
            return
        utterance = msg.get("voicePrompt", "")
        await self.send_text(self.backend.reply(utterance))

    async def handle_message(self, raw):
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return
        mtype = msg.get("type")
        if mtype == "setup":
            await self.handle_setup(msg)
        elif mtype == "prompt":
            await self.handle_prompt(msg)
        elif mtype in {"dtmf", "info", "error", "interrupt"}:
            pass
        # unknown message types are ignored


@app.get("/api/health")
async def health():
    return {"status": "ok", "backend": "echo"}


@app.websocket("/api/ws")
async def websocket_endpoint(websocket: fastapi.WebSocket):
    await websocket.accept()
    session = CallSession(websocket, EchoBackend())
    try:
        while True:
            raw = await websocket.receive_text()
            await session.handle_message(raw)
    except fastapi.WebSocketDisconnect:
        pass
