#!/usr/bin/env python3
"""Booking-hotline backend for the ConversationRelay server (Twilio Voice AI Hackathon).

Track 1 scenario: a restaurant booking hotline that does real work over a live
call. The slot machine (name, party size, date, time, confirm) is fully
deterministic so the hotline works with zero network access and zero spend.
When BOOKING_LLM=1, free-form utterances are additionally parsed by GLM flash
(one small call per turn, rate-spaced, deterministic parser kept as fallback),
so mixed utterances like "Saturday six pm for four, name Sam" land all slots
at once even when the regex parser would miss them.

Same interface as the hello-world EchoBackend: greeting(session) -> str and
reply(utterance, session) -> str. State is keyed by callSid.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

STORE_PATH = Path(os.environ.get(
    "BOOKING_STORE",
    str(Path(__file__).resolve().parent / "bookings.json"),
))

WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
TIME_WORDS = set(WORD_NUMBERS) | {"half", "quarter", "past", "noon"}


def _parse_party(text: str) -> int | None:
    m = re.search(r"\b(?:party of|table for|for)\s+(\d{1,2})\b", text, re.I)
    if m:
        n = int(m.group(1))
        if 1 <= n <= 30:
            return n
    for word, n in WORD_NUMBERS.items():
        if re.search(rf"\b{word}\b", text, re.I):
            if re.search(rf"\b(?:party of|table for|for)\s+{word}\b", text, re.I) or \
               re.search(rf"\b{word}\s+(people|persons?|guests?|of us)\b", text, re.I):
                return n
    return None


def _parse_weekday(text: str) -> str | None:
    low = text.lower()
    if "today" in low:
        return "today"
    if "tomorrow" in low:
        return "tomorrow"
    for day in WEEKDAYS:
        if re.search(rf"\b{day}\b", low) or re.search(rf"\b{day[:3]}\b", low):
            return day
    return None


def _parse_time(text: str) -> str | None:
    low = text.lower()
    if re.search(r"\bnoon\b", low):
        return "12:00"
    # digits: "at 7", "7:30 pm", "19:00"
    m = (re.search(r"\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", low)
         or re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", low)
         or re.search(r"\b(\d{1,2}):(\d{2})\b", low))
    if not m:
        # words: "at seven", "seven pm", "half past seven", "six in the evening"
        for word, n in WORD_NUMBERS.items():
            m = (re.search(rf"\bat\s+{word}\b", low)
                 or re.search(rf"\b{word}\s*(am|pm)\b", low)
                 or re.search(rf"\bhalf (?:past\s+)?{word}\b", low)
                 or re.search(rf"\b{word}\s+in the (evening|morning|afternoon)\b", low))
            if m:
                hour = n
                minute = 30 if "half" in m.group(0) else 0
                am = re.search(r"(am|pm)", m.group(0))
                ampm = am.group(1) if am else None
                return _fmt_time(hour, minute, ampm, low)
        return None
    hour = int(m.group(1))
    minute = m.group(2) or "00"
    ampm = m.group(3)
    return _fmt_time(hour, int(minute), ampm, low)


def _fmt_time(hour: int, minute: int, ampm: str | None, low: str = "") -> str | None:
    if hour > 23 or minute > 59 or hour == 0:
        return None
    if not ampm and re.search(r"in the evening", low):
        ampm = "pm"
    if not ampm and 1 <= hour <= 7:
        ampm = "pm"  # spoken booking times default to evening
    if ampm == "pm" and hour < 12:
        hour += 12
    if ampm == "am" and hour == 12:
        hour = 0
    return f"{hour:02d}:{minute:02d}"


def _looks_like_name(word: str) -> bool:
    w = word.lower()
    return bool(re.fullmatch(r"[A-Z][a-z]{1,15}", word)) and w not in WORD_NUMBERS \
        and w not in TIME_WORDS and w not in WEEKDAYS


def _parse_name(text: str, stage: str) -> str | None:
    m = re.search(r"\b(?:name(?:'s| is| it's)?|under|call me)\s+([A-Z][a-z]{1,15})", text)
    if m and _looks_like_name(m.group(1)):
        return m.group(1)
    m = re.search(r"\b(?:this is|it's|its)\s+([A-Z][a-z]{1,15})\b", text)
    if m and _looks_like_name(m.group(1)):
        return m.group(1)
    if stage == "ask_name":
        tokens = [t for t in re.split(r"[\s,.!?]+", text.strip()) if t]
        if len(tokens) == 1 and _looks_like_name(tokens[0]):
            return tokens[0]
    return None


class BookingBackend:
    """Deterministic booking state machine with optional GLM-flash slot extraction."""

    def __init__(self, restaurant: str = "Leveller Bistro") -> None:
        self.restaurant = restaurant
        self.states: dict[str, dict] = {}
        self._load_store()

    # ---------- storage ----------
    def _load_store(self) -> None:
        try:
            self.bookings = json.loads(STORE_PATH.read_text())
        except Exception:
            self.bookings = []

    def _save_store(self) -> None:
        try:
            STORE_PATH.write_text(json.dumps(self.bookings, indent=1))
        except Exception:
            pass

    # ---------- interface ----------
    def greeting(self, session: Any) -> str:
        self.states[session.call_sid or "anon"] = {"stage": "ask_name", "slots": {}, "last_raw": ""}
        return (f"Thanks for calling {self.restaurant}. I can take a booking or cancel one. "
                "What would you like to do?")

    def reply(self, utterance: str, session: Any) -> str:
        st = self.states.setdefault(session.call_sid or "anon",
                                    {"stage": "ask_name", "slots": {}, "last_raw": ""})
        text = (utterance or "").strip()
        low = text.lower()
        st["last_raw"] = text

        # global intents first
        if re.search(r"\b(cancel)\b", low) and st["stage"] != "confirm_cancel":
            if any(b for b in self.bookings if b.get("call_sid") == (session.call_sid or "anon")
                   and b.get("status") == "booked"):
                st["stage"] = "confirm_cancel"
                return ("I found your booking. Just to confirm, would you like me to cancel it? "
                        "Say yes to cancel or no to keep it.")
            return "I don't have an active booking on this call. Would you like to make one?"
        if st["stage"] == "confirm_cancel":
            if re.search(r"\b(yes|yeah|yep|confirm|please)\b", low):
                for b in self.bookings:
                    if b.get("call_sid") == (session.call_sid or "anon") and b.get("status") == "booked":
                        b["status"] = "cancelled"
                self._save_store()
                st.update({"stage": "done", "slots": {}})
                return "Your booking is cancelled. Is there anything else I can help with?"
            if re.search(r"\b(no|nope|keep|stay)\b", low):
                st["stage"] = "done"
                return "No problem, your booking stays as it is. Is there anything else?"
            return "Sorry, I need a yes or a no. Should I cancel the booking?"
        if re.search(r"\b(what|which|repeat|summary|details)\b.*\b(book)\b", low) or \
           re.search(r"\bbook\b.*\b(again|details)\b", low):
            mine = [b for b in self.bookings if b.get("call_sid") == (session.call_sid or "anon")
                    and b.get("status") == "booked"]
            if mine:
                b = mine[-1]
                return (f"You have a table for {b['party']} under {b['name']} "
                        f"{self._date_phrase(b['date'])} at {b['time']}, reference "
                        f"{b['reference']}. Anything else?")
        if re.search(r"\b(hello|hi|hey|good (morning|afternoon|evening))\b", low) and \
                st["stage"] == "ask_name" and not st["slots"]:
            return ("Hello! Would you like to book a table? Just say book, or tell me the day "
                    "and time you have in mind.")

        # slot extraction (LLM first when enabled, deterministic always as floor)
        slots: dict = {}
        if os.environ.get("BOOKING_LLM") == "1":
            slots = _sanitise_llm_slots(_llm_extract(text) or {})
        for key, fn in (("party", _parse_party), ("date", _parse_weekday), ("time", _parse_time)):
            if not slots.get(key):
                v = fn(text)
                if v is not None:
                    slots[key] = v
        name = _parse_name(text, st["stage"])
        if name and not slots.get("name"):
            slots["name"] = name

        # a fresh booking request (after done, or an explicit new/another booking)
        # restarts slot collection; ordinary corrections just merge slots
        new_booking = (
            (st["stage"] == "done" and re.search(r"\b(book|reserve|table)\b", low))
            or re.search(r"\b(book|reserve)\b.*\b(again|another|new|different)\b", low)
            or re.search(r"\b(another|new|different)\b.*\b(book|table)\b", low)
        )
        if new_booking and st["stage"] not in ("confirm", "ask_name"):
            st["slots"] = dict(slots)
            st["stage"] = "collect"
        else:
            for k, v in slots.items():
                if v:
                    st["slots"][k] = v

        return self._advance(st, session)

    # ---------- state machine ----------
    @staticmethod
    def _date_phrase(date: str) -> str:
        return date if date in ("today", "tomorrow") else f"on {date}"

    def _advance(self, st: dict, session: Any) -> str:
        s = st["slots"]
        raw = (st.get("last_raw") or "").lower()
        if st["stage"] in ("ask_name", "collect"):
            if "name" not in s:
                st["stage"] = "ask_name"
                if any(k in s for k in ("party", "date", "time")):
                    return "Lovely. And what name should I put the booking under?"
                return "Certainly, I can book a table. What name should I put the booking under?"
            if "party" not in s:
                st["stage"] = "collect"
                return f"Thanks {s['name']}. How many people is the table for?"
            if "date" not in s:
                st["stage"] = "collect"
                return "Which day would you like the table?"
            if "time" not in s:
                st["stage"] = "collect"
                return f"And what time {self._date_phrase(s['date'])}?"
            st["stage"] = "confirm"
            return (f"So that is a table for {s['party']} under {s['name']} "
                    f"{self._date_phrase(s['date'])} at {s['time']}. Shall I book it?")
        if st["stage"] == "confirm":
            if re.search(r"\b(yes|yeah|yep|sure|please|go ahead|confirm|do it|that's right|correct)\b", raw):
                ref = "RR-" + hashlib.sha1(
                    f"{session.call_sid}{s['name']}{s['date']}{s['time']}{time.time()}".encode()
                ).hexdigest()[:6].upper()
                self.bookings.append({"call_sid": session.call_sid or "anon", "name": s["name"],
                                      "party": s["party"], "date": s["date"], "time": s["time"],
                                      "reference": ref, "status": "booked"})
                self._save_store()
                st["stage"] = "done"
                return (f"You are booked. A table for {s['party']} under {s['name']} "
                        f"{self._date_phrase(s['date'])} at {s['time']}, reference {ref}. "
                        "We look forward to seeing you.")
            if re.search(r"\b(no|nope|wrong|change|actually|wait|stop)\b", raw):
                st["stage"] = "collect"
                return "No problem, let's fix that. What should change?"
            st["stage"] = "collect"
            return "Sorry, I did not catch that. Shall I book the table, yes or no?"
        if st["stage"] == "done":
            return "Is there anything else I can help you with?"
        return "Sorry about that. Could you say that again?"


# ---------- optional GLM-flash extraction ----------

_LLM_LOCK = threading.Lock()
_LLM_LAST = [0.0]
LLM_MIN_SPACING = 15.0

_LLM_PROMPT = """Extract booking details from this restaurant phone-call utterance.
Return ONE strict JSON object with exactly these keys: name (string or null),
party (integer or null), date (lowercase weekday word, or "today", "tomorrow", or null),
time ("HH:MM" 24h, evening times assumed pm when ambiguous, or null), intent
(one of: book, cancel, confirm_yes, confirm_no, question, other).
Facts only from the utterance. JSON only.
Utterance: """


def _sanitise_llm_slots(out: dict) -> dict:
    clean: dict = {}
    name = out.get("name")
    if isinstance(name, str) and 1 < len(name) <= 40 and re.fullmatch(r"[A-Za-z' \-]+", name):
        clean["name"] = name.title()
    party = out.get("party")
    if isinstance(party, int) and 1 <= party <= 30:
        clean["party"] = party
    date = out.get("date")
    if isinstance(date, str) and (date in WEEKDAYS or date in ("today", "tomorrow")):
        clean["date"] = date
    tim = out.get("time")
    if isinstance(tim, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", tim):
        clean["time"] = tim
    return clean


def _llm_extract(text: str) -> dict | None:
    try:
        import urllib.request

        while True:
            with _LLM_LOCK:
                wait = _LLM_LAST[0] + LLM_MIN_SPACING - time.time()
                if wait <= 0:
                    _LLM_LAST[0] = time.time()
                    break
            time.sleep(min(wait, 5))

        def key() -> str:
            k = os.environ.get("GLM_API_KEY")
            if not k:
                raise RuntimeError("no GLM key available (set GLM_API_KEY)")
            return k

        payload = json.dumps({
            "model": "glm-5.3-flash",
            "messages": [{"role": "user", "content": _LLM_PROMPT + text}],
            "temperature": 0.1,
            "max_tokens": 150,
        }).encode()
        req = urllib.request.Request(
            "https://api.z.ai/api/coding/paas/v4/chat/completions",
            data=payload,
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + key()},
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read())
        content = d["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", content, re.S)
        if not m:
            return None
        return json.loads(m.group(0))
    except Exception:
        return None
