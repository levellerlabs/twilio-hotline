"""ConversationRelay WebSocket hotline for Vercel Functions.

Protocol reference (verified 2026-12-06):
https://www.twilio.com/docs/voice/conversationrelay/websocket-messages

Inbound: setup, prompt, dtmf, interrupt, info, error.
Outbound: text, play, sendDigits, language, config, hints, end.

Conversation Relay performs speech-to-text and text-to-speech itself; this
server only exchanges JSON text frames. Backend is selected by the
CR_BACKEND environment variable: "booking" runs the deterministic booking
hotline (booking_hotline.py, Track 1 scenario); anything else runs the
deterministic echo agent used for transport testing.

Deployment notes: booking state persists to BOOKING_STORE (set it to
/tmp/bookings.json on Vercel, the function filesystem is read-only
elsewhere). vercel.json includeFiles must carry booking_hotline.py too.
"""
import asyncio
import json
import os

import fastapi
from twilio.request_validator import RequestValidator

DEFAULT_GREETING = "Thanks for calling. How can I help you today?"
app = fastapi.FastAPI()
MAX_MESSAGE = 16_384
IDLE_SECONDS = 30
CALL_SECONDS = 600
MAX_SESSIONS = 12
active_sessions = 0


def booking_requested() -> bool:
    return os.environ.get("CR_BACKEND", "").strip().lower() == "booking"


def make_backend():
    """Select the backend: booking hotline (CR_BACKEND=booking) or echo default."""
    if booking_requested():
        from booking_hotline import BookingBackend

        return BookingBackend()
    return EchoBackend()


class EchoBackend:
    """Deterministic offline backend. Swap for an LLM-backed implementation later."""

    def greeting(self, session=None) -> str:
        return DEFAULT_GREETING

    def reply(self, utterance: str, session=None) -> str:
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
        parameters = msg.get("customParameters")
        if isinstance(parameters, dict):
            self.custom_parameters = parameters
        await self.send_text(self.backend.greeting(self))

    async def handle_prompt(self, msg):
        if not msg.get("last"):
            return
        utterance = msg.get("voicePrompt", "")
        if isinstance(utterance, str):
            await self.send_text(self.backend.reply(utterance[:2000], self))

    async def handle_message(self, raw):
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(msg, dict):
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
    return {"status": "ok", "backend": "booking" if booking_requested() else "echo"}


@app.websocket("/api/ws")
async def websocket_endpoint(websocket: fastapi.WebSocket):
    global active_sessions
    signing_key = os.environ.get("TWILIO_AUTH_TOKEN")
    url = os.environ.get("TWILIO_WEBSOCKET_URL", "")
    signature = websocket.headers.get("x-twilio-signature", "")
    if (not signing_key or not url.startswith("wss://") or not url.endswith("/api/ws")
            or websocket.url.query or not signature
            or not RequestValidator(signing_key).validate(url, {}, signature)):
        await websocket.close(code=1008)
        return
    if active_sessions >= MAX_SESSIONS:
        await websocket.close(code=1013)
        return
    active_sessions += 1
    try:
        await websocket.accept()
        session = CallSession(websocket, make_backend())
        async with asyncio.timeout(CALL_SECONDS):
            while True:
                event = await asyncio.wait_for(websocket.receive(), IDLE_SECONDS)
                if event["type"] == "websocket.disconnect":
                    return
                raw = event.get("text")
                if not isinstance(raw, str):
                    await websocket.close(code=1003)
                    return
                if len(raw.encode("utf-8")) > MAX_MESSAGE:
                    await websocket.close(code=1009)
                    return
                await session.handle_message(raw)
    except TimeoutError:
        await websocket.close(code=1000)
    except fastapi.WebSocketDisconnect:
        pass
    finally:
        active_sessions -= 1
