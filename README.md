# ConversationRelay hotline

A Twilio ConversationRelay WebSocket hotline backend built as a Vercel
Function. It speaks the ConversationRelay JSON message protocol (setup,
prompt, dtmf, interrupt, info, error inbound; text, play, sendDigits,
language, config, hints, end outbound) over WebSocket.

Conversation Relay performs speech-to-text and text-to-speech at Twilio, so
this server only exchanges JSON text frames. The bundled backend is a
deterministic echo agent that keeps the transport testable with zero paid
services; an LLM-backed slot-machine booking agent slots in behind the same
session interface.

## Run locally

```
pip install fastapi "uvicorn[standard]"
uvicorn app:app --host localhost --port 8081
```

- WebSocket endpoint: `ws://localhost:8081/api/ws`
- Health check: `http://localhost:8081/api/health`

## Deploy

Deployed on Vercel (Fluid compute). WebSocket connections close at the
function maximum duration, so clients should reconnect on close.

## Protocol notes

- `setup` starts a call and carries `callSid` plus optional `customParameters`;
  the server replies with a greeting `text` token so Twilio synthesises speech
  immediately.
- `prompt` messages carry `voicePrompt` transcripts; interim messages have
  `last: false` and are ignored, only finished turns get replies.
- `interrupt` tells the server the caller started talking while it was
  speaking; streaming replies should be cancelled there.

## License

MIT


Deployment note: production serves the booking hotline backend (CR_BACKEND=booking).
