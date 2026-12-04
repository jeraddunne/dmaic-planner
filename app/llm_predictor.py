"""The paid-LLM backend: a frontier model on the U-M AI gateway scores each narrative,
and the local c2 model answers whenever the LLM cannot.

    DMAIC_MODEL=llm python -m app.main

The key never leaves the server. The browser and the /predict API only ever see the
route probabilities and the model's one-sentence reason, never the key or the
gateway URL.

Environment (put them in .env.local for local runs; on Cloud Run the key comes
from Secret Manager, see deploy/README.md):

  UMICH_API_KEY         required. Your U-M (Flint) toolkit key.
  UMICH_BASE_URL        gateway base, default https://api.toolkit.umgpt.umich.edu/v1
  DMAIC_LLM_MODEL       gateway model id, default gpt-5.6-terra
  DMAIC_LLM_API         chat (POST /chat/completions, default) or responses
                        (POST /responses, the API Codex uses)
  DMAIC_LLM_DAILY_CAP   gateway calls allowed per server instance per UTC day,
                        default 200. Past it, c2 answers. 0 turns the LLM off.
  DMAIC_LLM_TIMEOUT     seconds to wait for one gateway reply, default 45
  DMAIC_LLM_RETRIES     extra tries after a failed or unparseable reply, default 1
  DMAIC_LLM_BLEND       the local model's weight in the shown probabilities, default
                        0.5 (see LLMPredictor). 0 shows the raw LLM probabilities.

When does c2 answer instead? No key, the cap is reached, the gateway errors or
times out on every try, or the reply cannot be parsed. The result says so in
`note`, and `answered_by` names the model that actually answered.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime, timezone
from typing import Callable, Sequence

from dmaic_planner import reality_check as rc
from dmaic_planner.schema import METHODOLOGIES

from app.predictor import Prediction, Predictor

log = logging.getLogger(__name__)

DEFAULT_BASE = "https://api.toolkit.umgpt.umich.edu/v1"
DEFAULT_MODEL = "gpt-5.6-terra"  # the model the U-M Codex setup instructions name

SYSTEM = ("You triage process-problem narratives for a continuous-improvement team. "
          "Apply the rubric exactly as written. Answer with JSON only.")

# The same zero-shot rubric the Phase 2 reality check and LLM baseline used, so the
# app's LLM answers are comparable with those runs. Only the output block differs:
# the app needs a probability for every route, not a single label.
OUTPUT = """## Output

Give your probability, from 0 to 100, that each methodology is the right one for
this narrative. The five numbers must sum to 100. Return only this JSON object, no
other text:
{"probabilities": {"JUST_DO_IT": <n>, "KAIZEN_EVENT": <n>, "DMAIC": <n>, "DMADV": <n>, "NOT_CPI": <n>},
 "brief_reason": "<one sentence on the deciding facts in the narrative>"}
"""
RUBRIC = rc.RUBRIC.split("## Output")[0].rstrip() + "\n\n" + OUTPUT

MAX_REASON = 300

# How many requests one server instance handles at once in LLM mode. Gateway calls
# spend most of their time waiting on the network, so one at a time would queue
# every visitor behind the slowest reply. The local models keep Gradio's default of 1.
LLM_CONCURRENCY = 8


def build_prompt(narrative: str) -> str:
    return f"{RUBRIC}\n## Narrative\n\n{narrative.strip()}\n"


class ParseError(ValueError):
    pass


def parse_reply(text: str) -> tuple[dict[str, float], str]:
    """Reply -> ({route: probability}, reason). Raises ParseError on anything unusable."""
    raw = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.+?)```", raw, re.S)
    if fenced:
        raw = fenced.group(1).strip()
    brace = re.search(r"\{.*\}", raw, re.S)
    if not brace:
        raise ParseError("no JSON object in reply")
    try:
        obj = json.loads(brace.group(0))
    except json.JSONDecodeError as e:
        raise ParseError(f"invalid JSON: {e}") from None
    probs = obj.get("probabilities") if isinstance(obj, dict) else None
    if not isinstance(probs, dict):
        raise ParseError("no probabilities object")
    clean = {}
    for code in METHODOLOGIES:
        value = probs.get(code)
        if isinstance(value, str):
            value = value.strip().rstrip("%")
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ParseError(f"missing or non-numeric probability for {code}") from None
        if not 0 <= number <= 100:
            raise ParseError(f"probability for {code} out of range: {number}")
        clean[code] = number
    if sum(clean.values()) <= 0:
        raise ParseError("probabilities sum to zero")
    reason = obj.get("brief_reason", "")
    reason = " ".join(str(reason).split())[:MAX_REASON] if reason else ""
    return clean, reason


class DailyBudget:
    """Counts gateway calls per UTC day, per server instance. Thread-safe."""

    def __init__(self, cap: int, clock: Callable[[], datetime] | None = None):
        self.cap = max(0, cap)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._day = None
        self.used = 0

    def take(self) -> bool:
        with self._lock:
            today = self.clock().date()
            if today != self._day:
                self._day, self.used = today, 0
            if self.used >= self.cap:
                return False
            self.used += 1
            return True


def responses_text(data: dict) -> str:
    """The reply text from a /responses result: every output_text part of every message."""
    if isinstance(data.get("output_text"), str):
        return data["output_text"]
    return "".join(part.get("text", "")
                   for item in data.get("output", []) if item.get("type") == "message"
                   for part in item.get("content", []) if part.get("type") == "output_text")


def gateway_caller(base: str, key: str, model: str, timeout: int, api: str = "chat") -> Callable[[str], str]:
    """prompt -> reply text, one OpenAI-style call through the U-M gateway.

    api="chat" uses /chat/completions; api="responses" uses /responses, the API the
    Codex CLI uses, for models the gateway serves only there. No temperature is
    sent: the gpt-5 reasoning family rejects anything but its default."""
    if api not in ("chat", "responses"):
        raise ValueError(f"DMAIC_LLM_API must be chat or responses, not {api!r}")
    headers = {"Authorization": f"Bearer {key}", "api-key": key}

    if api == "responses":
        url = rc.endpoint(base, "responses")

        def call(prompt: str) -> str:
            return responses_text(rc.post_json(url, headers, {
                "model": model, "instructions": SYSTEM, "input": prompt}, timeout=timeout))
        return call

    url = rc.endpoint(base, "chat/completions")

    def call(prompt: str) -> str:
        data = rc.post_json(url, headers, {
            "model": model,
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": prompt}],
        }, timeout=timeout)
        return data["choices"][0]["message"]["content"]

    return call


class LLMPredictor(Predictor):
    """Asks the LLM, blends its probabilities with the local model's, and falls back to
    the local model alone when the LLM cannot answer.

    blend is the local model's weight in the shown probabilities. 0.5 is the default
    because the paired validation (docs/phase3/llm_validation.md) found the 50/50 blend
    better calibrated than either model alone: the raw LLM said 80-100% and was right
    about half the time. 0 shows the raw LLM."""

    name = "llm"

    def __init__(self, call: Callable[[str], str] | None, model: str, fallback: Predictor,
                 budget: DailyBudget, retries: int = 1, blend: float = 0.5):
        if not 0 <= blend < 1:
            raise ValueError(f"blend must be in [0, 1), got {blend}")
        self.call = call
        self.model = model
        self.fallback = fallback
        self.budget = budget
        self.retries = max(0, retries)
        self.blend = blend
        mix = (f"blended {1 - blend:.0%}/{blend:.0%} with {fallback.version}" if blend
               else f"with {fallback.version} as fallback")
        self.version = f"{model} via the U-M AI gateway, {mix}"
        # Tiers belong to the fallback: they were cross-validated on c2, so the
        # service shows them only on answers c2 gave (see PlannerService.tier).
        self.tiers = fallback.tiers
        # Several gateway calls may run at once (see LLM_CONCURRENCY); the local
        # model is not guaranteed thread-safe, so it runs one request at a time.
        self._fallback_lock = threading.Lock()

    def warm_up(self) -> None:
        """Warm the local model only. A gateway call on every cold start would spend
        the budget on nobody."""
        with self._fallback_lock:
            self.fallback.predict(["Requests wait in a shared inbox for days before anyone "
                                   "picks them up, and nobody is sure why some take weeks."])

    def _ask(self, text: str) -> tuple[Prediction | None, str]:
        if self.call is None:
            return None, "The LLM is not configured on this server (no API key), so the local model answered."
        if not self.budget.take():
            return None, "Today's LLM allowance on this server is used up, so the local model answered."
        prompt = build_prompt(text)
        for attempt in range(1 + self.retries):
            if attempt and not self.budget.take():
                break
            try:
                probs, reason = parse_reply(self.call(prompt))
                llm = Prediction.from_scores(probs, source="llm", reason=reason)
                return (self._blend(text, llm) if self.blend else llm), ""
            except ParseError as e:
                log.warning("LLM reply unusable (attempt %d): %s", attempt + 1, e)
            except Exception as e:  # network, HTTP, timeout, unexpected shape
                # Log the error class and first line only: never the narrative, never the key.
                first = str(e).splitlines()[0][:200] if str(e) else ""
                log.warning("LLM call failed (attempt %d): %s: %s", attempt + 1, type(e).__name__, first)
                if first.startswith(("HTTP 401", "HTTP 403")):
                    # A rejected key fails the same way every time; do not spend a retry.
                    log.error("the gateway rejected UMICH_API_KEY; rotate it and update the secret")
                    break
        return None, "The LLM did not answer usably, so the local model answered."

    def _local(self, text: str) -> Prediction:
        with self._fallback_lock:
            return self.fallback.predict([text])[0]

    def _blend(self, text: str, llm: Prediction) -> Prediction:
        local = self._local(text)
        mixed = {m: (1 - self.blend) * llm.probabilities[m] + self.blend * local.probabilities[m]
                 for m in METHODOLOGIES}
        return Prediction.from_scores(mixed, source="blend", reason=llm.reason, llm_label=llm.label)

    def predict(self, texts: Sequence[str]) -> list[Prediction]:
        out = []
        for text in texts:
            prediction, note = self._ask(text)
            if prediction is None:
                local = self._local(text)
                prediction = Prediction(local.label, local.probabilities,
                                        source=self.fallback.name, note=note)
            out.append(prediction)
        return out


def _int_env(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    return int(value) if value else default


def load_llm(fallback: Callable[[], Predictor]) -> LLMPredictor:
    rc.load_dotenv()  # local runs: .env.local. The container has no such file.
    key = os.environ.get("UMICH_API_KEY", "").strip()
    base = os.environ.get("UMICH_BASE_URL", "").strip().strip('"') or DEFAULT_BASE
    model = os.environ.get("DMAIC_LLM_MODEL", "").strip() or DEFAULT_MODEL
    api = os.environ.get("DMAIC_LLM_API", "").strip().lower() or "chat"
    call = gateway_caller(base, key, model, _int_env("DMAIC_LLM_TIMEOUT", 45), api) if key else None
    if call is None:
        log.warning("UMICH_API_KEY is not set: every answer will come from the fallback model")
    budget = DailyBudget(_int_env("DMAIC_LLM_DAILY_CAP", 200))
    blend = float(os.environ.get("DMAIC_LLM_BLEND", "").strip() or 0.5)
    return LLMPredictor(call, model, fallback(), budget, retries=_int_env("DMAIC_LLM_RETRIES", 1), blend=blend)


def probe() -> int:
    """One short call per API through the gateway with the configured key and model.
    Prints which API works; never prints the key. Spends at most two calls."""
    rc.load_dotenv()
    key = os.environ.get("UMICH_API_KEY", "").strip()
    base = os.environ.get("UMICH_BASE_URL", "").strip().strip('"') or DEFAULT_BASE
    model = os.environ.get("DMAIC_LLM_MODEL", "").strip() or DEFAULT_MODEL
    if not key:
        print("UMICH_API_KEY is not set. Put it in .env.local (gitignored) and re-run.")
        return 2
    print(f"gateway {base}, model {model}, key of {len(key)} characters")
    prompt = build_prompt("Invoices wait two weeks for a second signature that policy no longer "
                          "requires, and everyone agrees the step can simply be removed today.")
    working = []
    for api in ("chat", "responses"):
        try:
            probs, reason = parse_reply(gateway_caller(base, key, model, 60, api)(prompt))
            print(f"  {api:9} OK   top route {max(probs, key=probs.get)}; reason: {reason[:90]}")
            working.append(api)
        except Exception as e:
            first = str(e).splitlines()[0][:160] if str(e) else type(e).__name__
            print(f"  {api:9} FAIL {first}")
            if first.startswith("HTTP 401"):
                print("  The gateway rejected the key: copy a fresh one from the U-M GPT Toolkit.")
                return 1
    if not working:
        return 1
    print(f"Use DMAIC_LLM_API={working[0]} (the app's default is chat).")
    return 0


if __name__ == "__main__":
    import sys
    if sys.argv[1:] != ["--probe"]:
        sys.exit("usage: python -m app.llm_predictor --probe")
    sys.exit(probe())
