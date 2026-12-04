"""The paid-LLM backend (app/llm_predictor.py), with a fake gateway: no test here
makes a network call or spends quota."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.llm_predictor import DailyBudget, LLMPredictor, ParseError, build_prompt, parse_reply
from app.predictor import PlaceholderPredictor
from app.service import PlannerService

TEXT = ("Travel vouchers sit in the approver's inbox for two to three weeks, and about a third "
        "come back for missing receipts. Nobody has measured where the time goes or why.")


def reply(probs: dict, reason: str = "The cause is unknown and the process exists.") -> str:
    return json.dumps({"probabilities": probs, "brief_reason": reason})


DMAIC_REPLY = reply({"JUST_DO_IT": 5, "KAIZEN_EVENT": 20, "DMAIC": 60, "DMADV": 10, "NOT_CPI": 5})


class FakeGateway:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def predictor(call, cap=10, retries=1, blend=0.0):
    """blend=0 (raw LLM) by default so these tests pin the LLM path; the blend has its own tests."""
    return LLMPredictor(call, "fake-model", PlaceholderPredictor(), DailyBudget(cap), retries=retries, blend=blend)


# --- parsing ---------------------------------------------------------------- #

def test_parse_plain_and_fenced():
    probs, reason = parse_reply(DMAIC_REPLY)
    assert probs["DMAIC"] == 60 and reason.startswith("The cause")
    probs, _ = parse_reply("Sure:\n```json\n" + DMAIC_REPLY + "\n```")
    assert probs["KAIZEN_EVENT"] == 20


def test_parse_accepts_percent_strings():
    probs, _ = parse_reply(reply({"JUST_DO_IT": "10%", "KAIZEN_EVENT": "10", "DMAIC": 50,
                                  "DMADV": 20, "NOT_CPI": 10}))
    assert probs["JUST_DO_IT"] == 10


@pytest.mark.parametrize("bad", [
    "no json here",
    '{"methodology": "DMAIC"}',
    reply({"JUST_DO_IT": 5, "KAIZEN_EVENT": 20, "DMAIC": 60, "DMADV": 10}),           # a route missing
    reply({"JUST_DO_IT": -5, "KAIZEN_EVENT": 20, "DMAIC": 60, "DMADV": 10, "NOT_CPI": 5}),
    reply({"JUST_DO_IT": 0, "KAIZEN_EVENT": 0, "DMAIC": 0, "DMADV": 0, "NOT_CPI": 0}),
    reply({"JUST_DO_IT": "lots", "KAIZEN_EVENT": 20, "DMAIC": 60, "DMADV": 10, "NOT_CPI": 5}),
])
def test_parse_rejects_unusable(bad):
    with pytest.raises(ParseError):
        parse_reply(bad)


def test_prompt_is_zero_shot_and_asks_for_probabilities():
    prompt = build_prompt(TEXT)
    assert TEXT in prompt and '"probabilities"' in prompt
    assert '"methodology": "<one label>"' not in prompt  # the old single-label output block is gone


# --- predicting ------------------------------------------------------------- #

def test_llm_answer_is_normalised_and_tagged():
    p = predictor(FakeGateway(DMAIC_REPLY)).predict([TEXT])[0]
    assert p.label == "DMAIC" and p.source == "llm" and p.note == ""
    assert abs(sum(p.probabilities.values()) - 1) < 1e-9
    assert p.probabilities["DMAIC"] == pytest.approx(0.6)


def test_retry_after_bad_reply_then_success():
    gw = FakeGateway("garbage", DMAIC_REPLY)
    p = predictor(gw).predict([TEXT])[0]
    assert p.source == "llm" and len(gw.prompts) == 2


def test_falls_back_to_local_model_on_errors():
    gw = FakeGateway(RuntimeError("HTTP 404 from gateway"), TimeoutError("slow"))
    p = predictor(gw).predict([TEXT])[0]
    assert p.source == "placeholder" and "local model answered" in p.note


def test_no_key_means_local_model():
    p = predictor(None).predict([TEXT])[0]
    assert p.source == "placeholder" and "no API key" in p.note


def test_daily_cap_stops_calls():
    gw = FakeGateway(DMAIC_REPLY, DMAIC_REPLY, DMAIC_REPLY)
    pred = predictor(gw, cap=2)
    results = pred.predict([TEXT, TEXT, TEXT])
    assert [r.source for r in results] == ["llm", "llm", "placeholder"]
    assert "allowance" in results[2].note and len(gw.prompts) == 2


def test_cap_zero_turns_llm_off():
    gw = FakeGateway()
    assert predictor(gw, cap=0).predict([TEXT])[0].source == "placeholder"
    assert gw.prompts == []


def test_budget_resets_each_utc_day():
    now = [datetime(2026, 12, 8, 23, 0, tzinfo=timezone.utc)]
    budget = DailyBudget(1, clock=lambda: now[0])
    assert budget.take() and not budget.take()
    now[0] += timedelta(hours=2)
    assert budget.take()


def test_retries_count_against_the_cap():
    gw = FakeGateway("garbage", DMAIC_REPLY)
    p = predictor(gw, cap=1).predict([TEXT])[0]
    assert p.source == "placeholder" and len(gw.prompts) == 1


def test_warm_up_never_calls_the_gateway():
    gw = FakeGateway()
    PlannerService(predictor(gw)).warm_up()
    assert gw.prompts == []


# --- through the service ---------------------------------------------------- #

def test_service_result_for_llm_answer():
    result = PlannerService(predictor(FakeGateway(DMAIC_REPLY))).classify(TEXT)
    assert result["ok"] and result["route_code"] == "DMAIC"
    assert result["answered_by"] == "llm"
    assert result["llm_reason"].startswith("The cause")
    assert result["tier"] is None  # c2's tiers are not shown on LLM answers
    assert "fake-model" in result["model_version"]


def test_service_result_for_fallback_answer_carries_note():
    result = PlannerService(predictor(None)).classify(TEXT)
    assert result["ok"] and result["answered_by"] == "placeholder"
    assert result["llm_reason"] == "" and "no API key" in result["note"]


def test_reason_is_escaped_in_the_page():
    pytest.importorskip("gradio")
    from app.main import render
    evil = reply({"JUST_DO_IT": 5, "KAIZEN_EVENT": 20, "DMAIC": 60, "DMADV": 10, "NOT_CPI": 5},
                 reason="<script>alert(1)</script>")
    headline = render(PlannerService(predictor(FakeGateway(evil))).classify(TEXT))[0]
    assert "<script>" not in headline and "&lt;script&gt;" in headline


def test_rejected_key_is_not_retried():
    gw = FakeGateway(RuntimeError("HTTP 401 from https://gateway/v1/chat/completions\n{}"), DMAIC_REPLY)
    p = predictor(gw, retries=3).predict([TEXT])[0]
    assert p.source == "placeholder" and len(gw.prompts) == 1


def test_responses_api_text_extraction():
    from app.llm_predictor import responses_text
    data = {"output": [{"type": "reasoning", "summary": []},
                       {"type": "message", "content": [{"type": "output_text", "text": DMAIC_REPLY}]}]}
    assert parse_reply(responses_text(data))[0]["DMAIC"] == 60
    assert responses_text({"output_text": "x"}) == "x"


# --- the 50/50 blend (the app's default) ------------------------------------ #

def test_blend_mixes_llm_and_local_probabilities():
    local = PlaceholderPredictor().predict([TEXT])[0]
    p = predictor(FakeGateway(DMAIC_REPLY), blend=0.5).predict([TEXT])[0]
    assert p.source == "blend" and p.llm_label == "DMAIC" and p.reason.startswith("The cause")
    llm = {"JUST_DO_IT": .05, "KAIZEN_EVENT": .20, "DMAIC": .60, "DMADV": .10, "NOT_CPI": .05}
    for m, v in p.probabilities.items():
        assert v == pytest.approx(0.5 * llm[m] + 0.5 * local.probabilities[m])
    assert abs(sum(p.probabilities.values()) - 1) < 1e-9


def test_blend_reason_names_the_llm_route_when_blend_disagrees():
    # The LLM leans Kaizen at 40%; the local model's firm vote can move the blended top route.
    soft = reply({"JUST_DO_IT": 15, "KAIZEN_EVENT": 40, "DMAIC": 15, "DMADV": 15, "NOT_CPI": 15})
    result = PlannerService(predictor(FakeGateway(soft), blend=0.5)).classify(TEXT)
    assert result["answered_by"] == "blend" and result["tier"] is None
    assert result["llm_route"] == "Kaizen Event"
    pytest.importorskip("gradio")
    from app.main import render
    assert "reasoning for Kaizen Event" in render(result)[0]


def test_blend_still_falls_back_when_llm_fails():
    p = predictor(FakeGateway(RuntimeError("HTTP 500"), RuntimeError("HTTP 500")), blend=0.5).predict([TEXT])[0]
    assert p.source == "placeholder" and p.llm_label == "" and "local model answered" in p.note


def test_blend_weight_validated_and_in_version():
    with pytest.raises(ValueError):
        predictor(None, blend=1.0)
    assert "blended 50%/50%" in predictor(None, blend=0.5).version
    assert "as fallback" in predictor(None, blend=0).version


# --- what the page tells people in LLM mode --------------------------------- #

def test_notes_match_who_answered():
    from app.labels import BLEND_NOTE, LLM_ONLY_NOTE, NO_TIERS_NOTE
    blend = PlannerService(predictor(FakeGateway(DMAIC_REPLY), blend=0.5)).classify(TEXT)
    raw = PlannerService(predictor(FakeGateway(DMAIC_REPLY), blend=0)).classify(TEXT)
    local = PlannerService(predictor(None)).classify(TEXT)
    assert blend["tier_note"] == BLEND_NOTE and raw["tier_note"] == LLM_ONLY_NOTE
    assert local["tier_note"] in ("", NO_TIERS_NOTE)  # c2's own tiers or the plain note, never the LLM ones


def test_llm_mode_page_discloses_the_gateway():
    pytest.importorskip("gradio")
    from app.labels import DISCLAIMER, LLM_DISCLAIMER
    from app.main import build_demo
    assert "AI gateway" in LLM_DISCLAIMER and "AI gateway" not in DISCLAIMER
    llm_page = build_demo(PlannerService(predictor(None))).config
    local_page = build_demo(PlannerService(PlaceholderPredictor())).config
    text = lambda cfg: " ".join(str(c.get("props", {}).get("value", "")) for c in cfg["components"])
    assert "AI gateway" in text(llm_page) and "AI gateway" not in text(local_page)
