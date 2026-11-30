"""The Groq client (agent step 6, D62, D71): OpenAI-compatible chat completions over plain HTTP, built around the
free tier's limits.

The binding limit is 8,000 tokens a minute per model for the whole account (shared with any other project on the
same account), and Groq counts each request's prompt plus its reserved reply length up front. So every call reserves
a tight reply length, the client tracks the remaining budget from the response headers and waits for the reset
instead of failing, and a 429 is retried once after the wait Groq names. The key is read from .env or the
environment (GROQ_API_KEY) and never printed or logged.
"""

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests

URL = "https://api.groq.com/openai/v1/chat/completions"
ROUTER = "openai/gpt-oss-120b"     # D62: the step where a mistake breaks the answer
WRITER = "openai/gpt-oss-20b"
MAX_WAIT = 65                      # seconds: longer than this, the agent says it is busy instead of waiting


class Busy(RuntimeError):
    """The free quota is used up for now: the agent says so, plainly. The message names Groq's limit."""


class Unreachable(Busy):
    """The model service could not be reached (connection reset, timeout, 5xx) after short retries (2026-11-30: a
    connection reset crashed the routing run). A Busy, so every caller already answers instead of crashing; the agent
    says it in its own words."""


NET_WAITS = (2, 5)        # seconds between attempts when the connection fails


class BadReply(ValueError):
    """The model's reply was cut off before a whole JSON object: like an unreadable reply (a ValueError)."""


def _limit_text(body: str) -> str:
    """Which limit a 429 names: 'tokens per day (TPD): Limit 200000, Used ...' (the account name left out)."""
    m = re.search(r"on (tokens|requests) per (minute|day) \((\w+)\): Limit (\d+), Used (\d+), Requested (\d+)", body)
    return (f"{m.group(1)} per {m.group(2)} ({m.group(3)}): limit {m.group(4)}, used {m.group(5)}, requested {m.group(6)}"
            if m else "rate limit reached")


def api_key(env_file: Path = Path(".env")) -> str:
    key = os.environ.get("GROQ_API_KEY")
    if not key and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("GROQ_API_KEY="):
                key = line.split("=", 1)[1].strip()
    if not key:
        raise RuntimeError("GROQ_API_KEY is not set (in .env or the environment)")
    return key


def _seconds(s: str | None) -> float:
    """'1m26.4s', '2.835s', '850ms' -> seconds."""
    if not s:
        return 0.0
    total = 0.0
    for num, unit in re.findall(r"([\d.]+)(ms|m|s|h)", s):
        total += float(num) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[unit]
    return total


@dataclass
class Usage:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    waited: float = 0.0
    by_model: dict = field(default_factory=dict)


class Groq:
    def __init__(self, key: str | None = None, session: requests.Session | None = None, max_wait: float = MAX_WAIT):
        self._key = key or api_key()
        self.max_wait = max_wait          # the app waits briefly; an evaluation run may wait out the minute
        self.last_limit = ""
        self.s = session or requests.Session()
        self.usage = Usage()
        self._budget: dict = {}      # model -> (remaining tokens, time the minute resets)

    def chat(self, model: str, system: str, user: str, max_tokens: int, json_mode: bool = True,
             reasoning: str = "low") -> tuple[str, dict]:
        need = (len(system) + len(user)) // 3 + max_tokens        # a cautious estimate of what the call reserves
        self._wait_for(model, need)
        body = {"model": model, "temperature": 0, "max_completion_tokens": max_tokens, "reasoning_effort": reasoning,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        for attempt in range(2):
            r = self._post(body)
            self._note(model, r.headers)
            if r.status_code == 429:
                self.last_limit = _limit_text(r.text)
            if r.status_code == 429 and attempt == 0:
                wait = _seconds(r.headers.get("retry-after", "") + "s") or self._retry_in(r.text) or 20
                if wait > self.max_wait:
                    raise Busy(self.last_limit)
                self._sleep(wait + 0.5)
                continue
            if r.status_code == 429:
                raise Busy(self.last_limit)
            if r.status_code == 400 and "json_validate_failed" in r.text:
                # the model ran out of room before a whole JSON reply (2026-11-29, the evaluation run): a failed
                # attempt the caller retries or turns into a question back, never a crash
                raise BadReply(f"no complete JSON reply within {max_tokens} tokens")
            if r.status_code >= 400:
                raise RuntimeError(f"Groq {r.status_code}: {r.text[:300]}")
            d = r.json()
            u = d.get("usage", {})
            self.usage.calls += 1
            self.usage.prompt_tokens += u.get("prompt_tokens", 0)
            self.usage.completion_tokens += u.get("completion_tokens", 0)
            m = self.usage.by_model.setdefault(model, [0, 0, 0])
            m[0] += 1
            m[1] += u.get("prompt_tokens", 0)
            m[2] += u.get("completion_tokens", 0)
            return d["choices"][0]["message"].get("content") or "", u
        raise Busy("the free quota for this model is used up for now")

    def _post(self, body: dict) -> requests.Response:
        """One request; a dropped connection, a timeout or a server error (5xx) is tried again twice, then Unreachable."""
        for wait in (*NET_WAITS, None):
            try:
                r = self.s.post(URL, headers={"Authorization": f"Bearer {self._key}"}, json=body, timeout=60)
                if r.status_code < 500:
                    return r
                why = f"Groq {r.status_code}"
            except (requests.ConnectionError, requests.Timeout) as e:
                why = type(e).__name__
            if wait is None:
                raise Unreachable(f"the model service could not be reached ({why})")
            self._sleep(wait)
        raise AssertionError("unreachable")

    def _note(self, model, h):
        rem, reset = h.get("x-ratelimit-remaining-tokens"), h.get("x-ratelimit-reset-tokens")
        if rem is not None:
            self._budget[model] = (int(rem), time.time() + _seconds(reset))

    def _wait_for(self, model, need):
        rem, reset_at = self._budget.get(model, (None, 0))
        if rem is not None and rem < need and reset_at > time.time():
            wait = reset_at - time.time()
            if wait > self.max_wait:
                raise Busy("the minute's token budget is used up")
            self._sleep(wait + 0.5)

    @staticmethod
    def _retry_in(text: str) -> float:
        m = re.search(r"try again in ([\dhms.]+)", text)
        return _seconds(m.group(1)) if m else 0.0

    def _sleep(self, s):
        self.usage.waited += s
        time.sleep(s)
