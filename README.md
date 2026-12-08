# Twilio ConversationRelay booking hotline

A Twilio ConversationRelay WebSocket hotline backend, deployed as a Vercel
Function. It speaks the ConversationRelay JSON message protocol (setup, prompt,
dtmf, interrupt, info, error inbound; text, play, sendDigits, language, config,
hints, end outbound) over WebSocket.

Conversation Relay performs speech-to-text and text-to-speech at Twilio, so
this server only exchanges JSON text frames.

## What it does

The production backend (`CR_BACKEND=booking`) is a deterministic restaurant
booking hotline:

- Multi-turn slot filling: name, party size, date, time
- Mixed utterances land several slots at once ("Saturday six pm for four, name Sam")
- Word-number time parsing ("half past seven", "six in the evening")
- Confirmation step that issues a booking reference and stores the booking
- Caller interruptions (barge-in) cancel the pending reply
- DTMF input accepted

A deterministic echo agent (default) keeps the transport testable with zero
paid services.

## Safety and limits

- Every WebSocket handshake is validated against the `x-twilio-signature`
  header (`TWILIO_AUTH_TOKEN` + `TWILIO_WEBSOCKET_URL` env); missing or bad
  signatures are closed with code 1008 before any session starts
- Message size capped at 16 KB; idle calls close at 30 s; calls close at
  10 minutes; at most 12 concurrent sessions
- Bookings persist to `BOOKING_STORE` (set to /tmp/bookings.json on Vercel,
  where the function filesystem is read-only elsewhere)
- Deterministic core, zero paid services: the optional `BOOKING_LLM=1` path
  adds one rate-spaced flash-model parse per turn and stays OFF in production

## Run locally

```
pip install -r requirements.txt "uvicorn[standard]"
uvicorn app:app --host localhost --port 8081
```

- WebSocket endpoint: `ws://localhost:8081/api/ws`
- Health check: `http://localhost:8081/api/health` reports the active backend

## Tests

```
python -m unittest test_ws_security -v
```

Covers signature enforcement: missing, invalid and malformed signatures are
rejected before any session starts.

## Deploy

Deployed on Vercel (Fluid compute). WebSocket connections close at the function
maximum duration, so clients reconnect on close. Production health endpoint
returns `{"status": "ok", "backend": "booking"}`.

## Protocol notes

- `setup` starts a call and carries `callSid` plus optional `customParameters`;
  the server replies with a greeting `text` token so Twilio synthesises speech
  immediately.
- `prompt` messages carry `voicePrompt` transcripts; interim messages have
  `last: false` and are ignored, only finished turns get replies.
- `interrupt` tells the server the caller started talking while it was
  speaking; streaming replies are cancelled there.

## License

MIT
