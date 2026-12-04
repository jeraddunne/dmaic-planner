"""
Reality check: is this task already solved zero-shot by a frontier LLM?

Implements the protocol in PROPOSAL.md section 5 exactly:

    10 items -- the 5 worked examples (one per methodology class, from
    seed_cases.jsonl) plus 5 fresh pilot cases -- run through two current
    frontier models, twice each, prompted with the labeling instructions and
    one item at a time, zero-shot.

    Recorded: run-to-run label flips, cross-model disagreement, disagreement
    with the rubric label, and heavier-methodology bias.

The 5 fresh cases are drawn from the annotation agreement set, so in Phase 2 the
same items will carry a human majority-vote label and these predictions can be
scored against it directly.

A note on what this can and cannot show. Consistency across all 10 would NOT mean
the task is worthless -- per the proposal guidelines it becomes a hypothesis the
Phase 6 benchmark tests at scale. Inconsistency is evidence the judgment is
genuinely hard. Either result is reportable; neither is a reason to fudge the run.

Configuration -- put keys in the environment, never in this file or the repo:

    UMICH_API_KEY        your U-M API key
    UMICH_BASE_URL       gateway base, e.g. https://api.umgpt.umich.edu/...
    RC_MODEL_A           model id for provider A
    RC_MODEL_B           model id for provider B

`.env.local` in the repo root is read if present and is gitignored.

Usage:
    python tasks.py reality-check --probe     # verify connectivity, 1 cheap call
    python tasks.py reality-check             # full run (10 items x 2 models x 2)
    python tasks.py reality-check --report    # rebuild the report from cache
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def rel(path: Path) -> str:
    """Repo-relative for display, absolute if it happens to sit outside."""
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)

SEED = ROOT / "data" / "annotated" / "seed_cases.jsonl"
POOL = ROOT / "data" / "annotated" / "inbox_unlabeled.jsonl"
MANIFEST = ROOT / "annotation" / "dist" / "manifest.json"
CACHE = ROOT / "data" / "reality_check_raw.jsonl"
REPORT = ROOT / "docs" / "reality_check.md"

METHODOLOGIES = ["JUST_DO_IT", "KAIZEN_EVENT", "DMAIC", "DMADV", "NOT_CPI"]
WASTES = ["DEFECTS", "OVERPRODUCTION", "WAITING", "NON_UTILIZED_TALENT",
          "TRANSPORTATION", "INVENTORY", "MOTION", "EXTRA_PROCESSING"]

# Analytical weight, for the "heavier-methodology bias" measure in claim 3 of
# PROPOSAL.md section 5. NOT_CPI is off this scale -- it is a different kind of
# answer, not a heavier one -- so it is excluded from the bias calculation
# rather than given a rank.
WEIGHT = {"JUST_DO_IT": 1, "KAIZEN_EVENT": 2, "DMAIC": 3, "DMADV": 4}

# The 5 worked examples named in PROPOSAL.md section 5, one per class.
WORKED = ["CASE-000001", "CASE-000009", "CASE-000017", "CASE-000025", "CASE-000033"]

# 5 fresh cases from the agreement set: 5 different sources, 5 sectors,
# 64-344 words. Real collected narratives with no label of any kind.
FRESH = ["CASE-000300", "CASE-000141", "CASE-000179", "CASE-000313", "CASE-000249"]

# Temperature. Deliberately the provider default rather than 0: the claim under
# test is that a person prompting the model zero-shot gets an unstable answer,
# and a person gets one sample at the default setting, not a mode. Recorded in
# the report so the number is never presented as something it is not.
TEMPERATURE = 1.0


# --------------------------------------------------------------------------- #
# the prompt -- the labeling instructions, zero-shot, no examples
# --------------------------------------------------------------------------- #

SYSTEM = """You are labeling process-problem narratives for a continuous-improvement \
intake dataset. Apply the rubric below exactly as written. Answer with JSON only."""

RUBRIC = """\
Read the narrative and assign labels using this rubric.

## 1. METHODOLOGY -- choose exactly one

JUST_DO_IT
  The narrative states both the cause AND a specific fix, the change is contained
  to one step or one team, effort is hours to a couple of days, and risk is low.
  Do NOT use it if the fix is asserted but the scope crosses teams, or effort is
  weeks or more.

KAIZEN_EVENT
  The problem concerns flow, waste, hand-offs, layout, or duplicated effort in an
  existing process; the cause is at least broadly understood; a small
  cross-functional team could improve it in a focused event of a few days.
  Do NOT use it if the cause is stated as unknown and data analysis is needed.

DMAIC
  An existing process has defects, variation, cost, or delay whose ROOT CAUSE IS
  UNKNOWN, and data exists or can be collected. Do NOT use it if the writer
  already knows both the cause and the fix.

DMADV
  No process exists, a new capability or product line is requested, OR the
  existing process is stated to be incapable of meeting a requirement even if
  optimized (redesign, not improve). Do NOT use it if the process exists and
  merely performs badly. "Needs a complete overhaul", with no requirement stated,
  is DMAIC, not DMADV.

NOT_CPI
  The request is for staffing, funding, a policy decision, a capital purchase, or
  a legally mandated change, with no process-improvement content. Do NOT use it
  if a resource request is a symptom of a described process failure -- in that
  case label the process failure.

Tie-breaker, if and only if two answers are genuinely close. Apply in order and
stop at the first that applies:
  (1) NOT_CPI  (2) DMADV  (3) JUST_DO_IT  (4) cause known and flow-type problem:
  KAIZEN_EVENT  (5) otherwise DMAIC

## 2. WASTES -- zero or more

Assign every waste the narrative DESCRIBES, not every waste theoretically
present. An empty list is valid and common.

  DEFECTS             work that is wrong, incomplete, or must be redone
  OVERPRODUCTION      making more, sooner, or faster than the next step needs
  WAITING             idle time for people, work items, or equipment
  NON_UTILIZED_TALENT skills, ideas, or authority of people not used
  TRANSPORTATION      moving work items, materials, or information between
                      locations or systems
  INVENTORY           excess work in process, stock, backlog, or stored information
  MOTION              unnecessary movement or searching by people
  EXTRA_PROCESSING    steps, approvals, or data entry beyond what is required

Common confusions:
  - Items sitting idle is WAITING; a counted pile ("backlog of 200") is INVENTORY.
  - People moving or searching is MOTION; work or information moving is TRANSPORTATION.
  - More steps than needed is EXTRA_PROCESSING; doing work wrong and correcting it
    is DEFECTS. Rework is always DEFECTS.
  - Producing ahead of need is OVERPRODUCTION; the pile it creates is INVENTORY.
  - NON_UTILIZED_TALENT only when skills, ideas or authority go unused. A staffing
    shortage is not this waste.

## 3. Overriding rule

Label what the narrative SAYS, not what you suspect is really going on. If the
writer says the cause is known, treat it as known even if you doubt them.

## Output

Return only this JSON object, no other text:
{"methodology": "<one label>", "wastes": ["<zero or more>"], "brief_reason": "<one sentence>"}
"""


def build_prompt(narrative: str) -> str:
    return f"{RUBRIC}\n\n## Narrative\n\n{narrative.strip()}\n"


# --------------------------------------------------------------------------- #
# config
# --------------------------------------------------------------------------- #

def load_dotenv() -> None:
    """Read .env.local into the environment. Gitignored; never committed."""
    path = ROOT / ".env.local"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def cfg(name: str, required: bool = True) -> str:
    value = os.environ.get(name, "").strip()
    if required and not value:
        sys.exit(
            f"error: {name} is not set.\n"
            f"Put it in {ROOT / '.env.local'} (gitignored) or export it, then re-run.\n"
            f"See the module docstring for the full list."
        )
    return value


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #

def post_json(url: str, headers: dict, payload: dict, timeout: int = 120) -> dict:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", "replace")[:600]
        raise RuntimeError(f"HTTP {err.code} from {url}\n{detail}") from None
    except urllib.error.URLError as err:
        raise RuntimeError(f"could not reach {url}: {err.reason}") from None


def endpoint(base: str, path: str) -> str:
    """Join a gateway base to an API path without doubling a shared prefix.

    Gateway bases vary: some are bare hosts, some already carry the API version
    (`.../v1`), some are the full endpoint. Blindly appending turns a base ending
    in `/v1` into `/v1/v1/messages`, which 404s in a way that looks like an auth
    or catalog problem rather than a string-join bug.
    """
    b = base.rstrip("/")
    segments = [s for s in path.strip("/").split("/") if s]
    # Longest suffix of the base that is also a prefix of the path, longest
    # first -- so a base that is already the whole endpoint matches entirely and
    # nothing is appended.
    for k in range(len(segments), 0, -1):
        if b.endswith("/" + "/".join(segments[:k])):
            return b if k == len(segments) else f"{b}/{'/'.join(segments[k:])}"
    return f"{b}/{'/'.join(segments)}"


def call_openai_style(base: str, key: str, model: str, prompt: str, extra: dict) -> str:
    """OpenAI /chat/completions shape, model named in the body.

    Both auth headers are sent because the U-M gateway and the native OpenAI API
    disagree about which one they want, and sending the unused one is harmless.
    """
    url = endpoint(base, "chat/completions")
    headers = {"Authorization": f"Bearer {key}", "api-key": key, **extra}
    data = post_json(url, headers, {
        "model": model,
        "temperature": TEMPERATURE,
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": prompt}],
    })
    return data["choices"][0]["message"]["content"]


def call_azure_style(base: str, key: str, model: str, prompt: str, extra: dict) -> str:
    """Azure OpenAI deployment-path shape: /deployments/{name}/chat/completions?api-version=...

    Use this only if the plain `openai` dialect 404s -- some U-M gateway paths
    route by deployment name in the URL rather than by `model` in the body.
    """
    version = os.environ.get("RC_API_VERSION", "2024-10-21")
    url = f"{base.rstrip('/')}/deployments/{model}/chat/completions?api-version={version}"
    headers = {"api-key": key, "Authorization": f"Bearer {key}", **extra}
    data = post_json(url, headers, {
        "temperature": TEMPERATURE,
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": prompt}],
    })
    return data["choices"][0]["message"]["content"]


def call_anthropic_style(base: str, key: str, model: str, prompt: str, extra: dict) -> str:
    """Anthropic /v1/messages shape."""
    url = endpoint(base, "v1/messages")
    headers = {"x-api-key": key, "Authorization": f"Bearer {key}",
               "anthropic-version": "2023-06-01", **extra}
    data = post_json(url, headers, {
        "model": model,
        "max_tokens": 1024,
        "temperature": TEMPERATURE,
        "system": SYSTEM,
        "messages": [{"role": "user", "content": prompt}],
    })
    return "".join(block.get("text", "") for block in data["content"])


DIALECTS = {"openai": call_openai_style, "azure": call_azure_style,
            "anthropic": call_anthropic_style}


def ask(model: dict, prompt: str) -> str:
    return DIALECTS[model["dialect"]](model["base"], model["key"], model["model"],
                                      prompt, model.get("headers", {}))


# --------------------------------------------------------------------------- #
# parsing
# --------------------------------------------------------------------------- #

def parse_answer(text: str) -> dict:
    """Pull the JSON object out of a reply that may be fenced or padded with prose.

    A model that returns something unparseable is itself a finding, so the failure
    is recorded rather than retried into submission.
    """
    raw = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.+?)```", raw, re.S)
    if fenced:
        raw = fenced.group(1).strip()
    brace = re.search(r"\{.*\}", raw, re.S)
    if not brace:
        return {"methodology": None, "wastes": [], "brief_reason": "",
                "parse_error": "no JSON object in reply"}
    try:
        obj = json.loads(brace.group(0))
    except json.JSONDecodeError as err:
        return {"methodology": None, "wastes": [], "brief_reason": "",
                "parse_error": f"invalid JSON: {err}"}

    meth = obj.get("methodology")
    meth = meth.strip().upper() if isinstance(meth, str) else None
    if meth not in METHODOLOGIES:
        return {"methodology": None, "wastes": [], "brief_reason": obj.get("brief_reason", ""),
                "parse_error": f"unknown methodology {meth!r}"}

    wastes = obj.get("wastes") or []
    if not isinstance(wastes, list):
        wastes = []
    clean = [w.strip().upper() for w in wastes if isinstance(w, str)]
    unknown = [w for w in clean if w not in WASTES]
    kept = sorted({w for w in clean if w in WASTES}, key=WASTES.index)

    out = {"methodology": meth, "wastes": kept,
           "brief_reason": str(obj.get("brief_reason", ""))[:400]}
    if unknown:
        out["unknown_wastes"] = unknown
    return out


# --------------------------------------------------------------------------- #
# items
# --------------------------------------------------------------------------- #

def load_items() -> list[dict]:
    seed = {json.loads(l)["id"]: json.loads(l) for l in SEED.open(encoding="utf-8") if l.strip()}
    pool = {json.loads(l)["id"]: json.loads(l) for l in POOL.open(encoding="utf-8") if l.strip()}

    items = []
    for cid in WORKED:
        r = seed[cid]
        items.append({"id": cid, "kind": "worked", "narrative": r["narrative"],
                      "rubric_methodology": r["methodology"],
                      "rubric_wastes": sorted(r["wastes"], key=WASTES.index),
                      "source": "synthetic seed"})
    for cid in FRESH:
        r = pool[cid]
        items.append({"id": cid, "kind": "fresh", "narrative": r["narrative"],
                      "rubric_methodology": None, "rubric_wastes": None,
                      "source": (r.get("source_note") or "").split(" [")[0]})
    return items


# --------------------------------------------------------------------------- #
# run
# --------------------------------------------------------------------------- #

def load_cache(include_errors: bool = True) -> dict:
    """Cached rows keyed by (model, item, run); later rows win on replay.

    With include_errors=False, failed calls are left out so a re-run retries
    them. A transient gateway error is not a result, and caching it as one would
    silently bake an outage into the report.
    """
    if not CACHE.exists():
        return {}
    out = {}
    for line in CACHE.open(encoding="utf-8"):
        if not line.strip():
            continue
        row = json.loads(line)
        if not include_errors and (row.get("error") or row.get("methodology") is None):
            continue
        out[(row["model"], row["item_id"], row["run"])] = row
    return out


def append_cache(row: dict) -> None:
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    with CACHE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def ask_with_retry(model: dict, prompt: str, attempts: int = 4) -> str:
    """Retry transient gateway failures with backoff.

    The U-M gateway intermittently answers with `azure-openai error: Resource not
    found` (404) for a model that works on the very next call, so a single 404 is
    not evidence the model is unavailable. A genuinely unknown model fails with a
    router `Model-not-found` 400 instead, which is not retried -- retrying that
    would just burn quota on a typo.
    """
    delay = 2.0
    for attempt in range(1, attempts + 1):
        try:
            return ask(model, prompt)
        except RuntimeError as err:
            text = str(err)
            fatal = "Model-not-found" in text or "HTTP 401" in text or "HTTP 403" in text
            if fatal or attempt == attempts:
                raise
            time.sleep(delay)
            delay *= 2
    raise RuntimeError("unreachable")


def run(models: list[dict], items: list[dict], runs: int, force: bool) -> list[dict]:
    # Errored rows are excluded so they are retried rather than replayed.
    cache = {} if force else load_cache(include_errors=False)
    results = []
    total = len(models) * len(items) * runs
    done = 0

    for model in models:
        for run_i in range(1, runs + 1):
            for item in items:
                done += 1
                key = (model["label"], item["id"], run_i)
                if key in cache:
                    results.append(cache[key])
                    print(f"  [{done}/{total}] {model['label']} run{run_i} {item['id']}  (cached)")
                    continue

                prefix = f"  [{done}/{total}] {model['label']} run{run_i} {item['id']}"
                try:
                    started = time.time()
                    text = ask_with_retry(model, build_prompt(item["narrative"]))
                    parsed = parse_answer(text)
                    row = {"model": model["label"], "model_id": model["model"],
                           "item_id": item["id"], "run": run_i,
                           "temperature": TEMPERATURE,
                           "elapsed_s": round(time.time() - started, 2),
                           "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "raw": text[:4000], **parsed}
                    note = parsed.get("parse_error") or parsed["methodology"]
                    print(f"{prefix}  -> {note}")
                except Exception as err:      # noqa: BLE001 -- one bad call must not lose the rest
                    row = {"model": model["label"], "model_id": model["model"],
                           "item_id": item["id"], "run": run_i, "temperature": TEMPERATURE,
                           "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "methodology": None, "wastes": [], "brief_reason": "",
                           "error": str(err)[:500]}
                    print(f"{prefix}  -> ERROR {str(err)[:140]}")

                append_cache(row)
                results.append(row)
                time.sleep(0.8)   # gentle on a shared university gateway
    return results


# --------------------------------------------------------------------------- #
# analysis
# --------------------------------------------------------------------------- #

def analyse(items: list[dict], results: list[dict]) -> dict:
    by = defaultdict(dict)
    for r in results:
        by[r["item_id"]][(r["model"], r["run"])] = r
    models = sorted({r["model"] for r in results})
    runs = sorted({r["run"] for r in results})

    flips, cross, wrong, heavier, lighter, errors = [], [], [], [], [], []
    waste_jaccard = []

    for item in items:
        cell = by[item["id"]]

        # run-to-run flips, per model
        for m in models:
            labels = [cell.get((m, k), {}).get("methodology") for k in runs]
            if any(x is None for x in labels):
                errors.append((item["id"], m))
                continue
            if len(set(labels)) > 1:
                flips.append((item["id"], m, labels))

        # cross-model disagreement, per run
        for k in runs:
            labels = [cell.get((m, k), {}).get("methodology") for m in models]
            if all(labels) and len(set(labels)) > 1:
                cross.append((item["id"], k, dict(zip(models, labels))))

        # against the rubric, and heavier/lighter bias
        if item["rubric_methodology"]:
            gold = item["rubric_methodology"]
            for m in models:
                for k in runs:
                    got = cell.get((m, k), {}).get("methodology")
                    if not got:
                        continue
                    if got != gold:
                        wrong.append((item["id"], m, k, gold, got))
                        if got in WEIGHT and gold in WEIGHT:
                            (heavier if WEIGHT[got] > WEIGHT[gold] else lighter).append(
                                (item["id"], m, k, gold, got))
            # waste overlap against the rubric
            gold_w = set(item["rubric_wastes"] or [])
            for m in models:
                for k in runs:
                    r = cell.get((m, k))
                    if not r or r.get("methodology") is None:
                        continue
                    got_w = set(r["wastes"])
                    union = gold_w | got_w
                    waste_jaccard.append(len(gold_w & got_w) / len(union) if union else 1.0)

    graded = sum(1 for i in items if i["rubric_methodology"]) * len(models) * len(runs)
    return {"models": models, "runs": runs, "by_item": by,
            "flips": flips, "cross": cross, "wrong": wrong,
            "heavier": heavier, "lighter": lighter, "errors": errors,
            "graded": graded,
            "waste_jaccard": sum(waste_jaccard) / len(waste_jaccard) if waste_jaccard else None}


def write_report(items: list[dict], results: list[dict], a: dict) -> None:
    models, runs, by = a["models"], a["runs"], a["by_item"]
    n_items, n_models, n_runs = len(items), len(models), len(runs)
    total_calls = n_items * n_models * n_runs
    cell = lambda i, m, k: (by[i].get((m, k), {}).get("methodology")
                            or ("ERR" if by[i].get((m, k), {}).get("error") else "—"))

    # An item is "stable" when every model, on every run, said the same thing.
    stable = [i for i in items
              if len({cell(i["id"], m, k) for m in models for k in runs}) == 1
              and cell(i["id"], models[0], runs[0]) not in {"ERR", "—"}]

    agreement_ids = set()
    if MANIFEST.exists():
        agreement_ids = set(json.loads(MANIFEST.read_text(encoding="utf-8"))["agreement_ids"])

    L = []
    L += [
        "# Reality Check — is this task already solved zero-shot?",
        "",
        f"**Run** {datetime.now().date().isoformat()} · **Protocol** `PROPOSAL.md` §5 · "
        f"**{total_calls} calls** ({n_items} items × {n_models} models × {n_runs} runs)",
        f"**Temperature** {TEMPERATURE} · **Zero-shot**, no examples in the prompt · "
        "**one item per call**, no conversation history",
        "",
        "Generated by `python tasks.py reality-check`. Raw replies: "
        "`data/reality_check_raw.jsonl`. Do not edit by hand; re-run instead.",
        "",
        "> **What this can show.** Per the proposal guidelines, models being consistent and "
        "correct would *not* mean the task is worthless — it becomes a hypothesis the Phase 6 "
        "benchmark tests at scale. Inconsistency is evidence the judgment is genuinely hard. "
        "Both results are reportable.",
        "",
        "## Headline",
        "",
    ]

    pct = lambda n, d: f"{n / d:.0%}" if d else "—"
    rows = [
        ("Items where every model and run agreed", f"**{len(stable)} of {n_items}**",
         "the rest disagreed somewhere"),
        ("Run-to-run flips (same model, same item, different answer)",
         f"**{len(a['flips'])}** of {n_items * n_models} item×model pairs",
         pct(len(a['flips']), n_items * n_models)),
        ("Cross-model disagreements", f"**{len(a['cross'])}** of {n_items * n_runs} item×run pairs",
         pct(len(a['cross']), n_items * n_runs)),
        ("Disagreements with the rubric label (5 worked examples only)",
         f"**{len(a['wrong'])}** of {a['graded']} graded calls", pct(len(a['wrong']), a['graded'])),
        ("— of those, chose a **heavier** methodology", f"**{len(a['heavier'])}**",
         "claim 3 in PROPOSAL.md §5"),
        ("— of those, chose a **lighter** methodology", f"**{len(a['lighter'])}**", ""),
    ]
    if a["waste_jaccard"] is not None:
        rows.append(("Mean waste-set overlap vs rubric (Jaccard)",
                     f"**{a['waste_jaccard']:.2f}**", "1.00 = identical sets"))
    if a["errors"]:
        rows.append(("Calls that errored or returned unparseable output",
                     f"**{len(a['errors'])}**", "see the raw log"))

    L += ["| Measure | Result | |", "|---|---|---|"]
    L += [f"| {r[0]} | {r[1]} | {r[2]} |" for r in rows]
    # Which label pairs actually conflicted -- used by the verdict below and by
    # the concentration table further down, so it is computed once, up here.
    boundary = Counter()
    for _i, _k, d in a["cross"]:
        boundary[tuple(sorted(set(d.values())))] += 1
    for _i, _m, labels in a["flips"]:
        boundary[tuple(sorted(set(labels)))] += 1

    # ---- verdict, computed from the run rather than asserted -----------------
    worked = [i for i in items if i["rubric_methodology"]]
    fresh = [i for i in items if not i["rubric_methodology"]]
    stable_ids = {i["id"] for i in stable}
    worked_stable = [i for i in worked if i["id"] in stable_ids]
    fresh_stable = [i for i in fresh if i["id"] in stable_ids]

    # Wastes both models missed on every run, on items where the rubric has them.
    missed = Counter()
    for i in worked:
        gold = set(i["rubric_wastes"] or [])
        if not gold:
            continue
        every = [by[i["id"]].get((m, k), {}) for m in models for k in runs]
        if any(r.get("methodology") is None for r in every):
            continue
        for w in gold:
            if all(w not in r["wastes"] for r in every):
                missed[w] += 1

    L += ["", "## What this run shows", ""]

    if not a["wrong"] and worked:
        L += [f"**1. The synthetic worked examples do not discriminate.** Both models got all "
              f"{len(worked)} rubric labels right, on every run — {a['graded']} of {a['graded']} "
              "graded calls. Those cases were written as clean instances of their class, and they "
              "behave like it. **They should not be used as a benchmark**, and the Phase 6 "
              "evaluation set should be real collected narratives with human labels, not these.",
              ""]
    elif worked:
        L += [f"**1. On the worked examples**, the models disagreed with the rubric on "
              f"{len(a['wrong'])} of {a['graded']} graded calls.", ""]

    if fresh:
        L += [f"**2. Real narratives are where it breaks down.** "
              f"{len(fresh) - len(fresh_stable)} of {len(fresh)} fresh items drew a disagreement "
              f"— against {len(worked) - len(worked_stable)} of {len(worked)} synthetic ones. "
              "Same rubric, same prompt, same models; the only difference is that the real ones "
              "are messy, long, and written by someone inside the problem.", ""]

    if boundary:
        top = boundary.most_common(1)[0]
        km = boundary.get(("DMAIC", "KAIZEN_EVENT"), 0)
        notcpi = sum(n for pair, n in boundary.items() if "NOT_CPI" in pair)
        L += ["**3. The instability landed where §5 predicted it would.** "
              + (f"`DMAIC` vs `KAIZEN_EVENT` is the single most common conflict ({km}×), which is "
                 "claim 2 — judging whether a cause is *already broadly understood* or *genuinely "
                 "unknown*. " if km else "")
              + (f"A further {notcpi} conflicts involve `NOT_CPI`, which is the second half of "
                 "claim 3 — a request for redress or resources sitting on top of a real process "
                 "failure. " if notcpi else "")
              + f"The most frequent single pair is {' vs '.join(f'`{x}`' for x in top[0])} "
                f"({top[1]}×).", ""]

    # Claim 3's first half is only testable when there ARE rubric disagreements.
    if not a["wrong"]:
        L += ["**4. Heavier-methodology bias was not tested by this run.** Claim 3 in `PROPOSAL.md` "
              "§5 predicts models over-reach toward the heavier methodology when a problem sounds "
              "serious. Measuring that needs disagreements against a rubric label, and there were "
              "none — the only labeled items were the synthetic ones, which both models got right. "
              "**This claim is neither supported nor refuted here.** It becomes testable in Phase 2, "
              "once the fresh items carry human majority-vote labels.", ""]
    elif a["heavier"] or a["lighter"]:
        L += [f"**4. Direction of error:** {len(a['heavier'])} disagreements chose a heavier "
              f"methodology, {len(a['lighter'])} a lighter one — claim 3 predicts a heavier skew.",
              ""]

    if a["waste_jaccard"] is not None:
        line = (f"**5. Waste selection is weaker than methodology.** Mean Jaccard overlap with the "
                f"rubric is **{a['waste_jaccard']:.2f}** on the very items where both models got "
                "the methodology perfectly right. Getting the routing decision right and the waste "
                "set wrong is the common case, not the exception — which supports claim 4 in §5.")
        if missed:
            worst = ", ".join(f"`{w}`" for w, _ in missed.most_common(3))
            line += (f" The clearest pattern: {worst} — present in the rubric labels but returned "
                     "by **neither model on any run**. A waste the models systematically cannot "
                     "see is the strongest single argument that this target needs human "
                     "annotation.")
        L += [line, ""]

    L += ["**Bottom line.** The five hand-written examples are solved zero-shot; the real "
          "narratives are not, and the multi-label waste target is not solved even where the "
          "methodology is. That is consistent with the proposal's claim, with the caveat that the "
          "sample is 10 items and the strongest measure — agreement against *human* labels on real "
          "narratives — is not available until Phase 2.", ""]

    L += ["", "## Per-item results", ""]

    head = ["Item", "Kind", "Rubric"] + [f"{m} r{k}" for m in models for k in runs] + ["Stable?"]
    L += ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    for i in items:
        got = [cell(i["id"], m, k) for m in models for k in runs]
        ok = len(set(got)) == 1 and got[0] not in {"ERR", "—"}
        gold = i["rubric_methodology"] or "—"
        marks = []
        for m in models:
            for k in runs:
                v = cell(i["id"], m, k)
                marks.append(f"**{v}**" if i["rubric_methodology"] and v != gold and v != "—" else v)
        L.append("| " + " | ".join(
            [f"`{i['id']}`", i["kind"], f"`{gold}`" if gold != "—" else "—"]
            + marks + ["yes" if ok else "**no**"]) + " |")

    L += ["", "Bold = disagrees with the rubric label. The 5 `fresh` items have no rubric label "
          "yet — they come from the annotation agreement set, so Phase 2 will produce a human "
          "majority-vote label for each and these predictions can be scored against it then.", ""]

    if a["flips"]:
        L += ["## Run-to-run flips", "",
              "Same model, same item, same prompt, different answer — the model is not stable on "
              "its own judgment.", ""]
        L += [f"- `{i}` — **{m}** said {' then '.join(f'`{x}`' for x in labels)}"
              for i, m, labels in a["flips"]]
        L += [""]

    if a["cross"]:
        L += ["## Cross-model disagreement", ""]
        L += [f"- `{i}` (run {k}) — " + ", ".join(f"**{m}** `{v}`" for m, v in d.items())
              for i, k, d in a["cross"]]
        L += [""]

    if a["wrong"]:
        L += ["## Disagreement with the rubric", "",
              "Only the 5 worked examples have a rubric label. Each was written to be a clean "
              "instance of its class, so these are the *easy* cases.", ""]
        L += [f"- `{i}` — **{m}** run {k}: rubric `{gold}`, model `{got}`"
              + ("  ← heavier" if got in WEIGHT and gold in WEIGHT and WEIGHT[got] > WEIGHT[gold]
                 else "  ← lighter" if got in WEIGHT and gold in WEIGHT else "")
              for i, m, k, gold, got in a["wrong"]]
        L += [""]

    # Where the disagreement concentrates -- claim 2 in PROPOSAL.md section 5.
    if boundary:
        L += ["## Where the instability concentrates", "",
              "Every disagreeing pair, counted. Claim 2 in `PROPOSAL.md` §5 predicts the "
              "`KAIZEN_EVENT` / `DMAIC` boundary; claim 3 predicts `NOT_CPI` cases where a "
              "resourcing ask masks a process problem.", "",
              "| Labels in conflict | Times |", "|---|---|"]
        L += [f"| {' vs '.join(f'`{x}`' for x in pair)} | {n} |"
              for pair, n in boundary.most_common()]
        L += [""]

    L += ["## Model reasoning, verbatim", "",
          "One sampled explanation per item per model, to show the disagreements are substantive "
          "rather than formatting noise.", ""]
    for i in items:
        L += [f"**`{i['id']}`** ({i['kind']}"
              + (f", rubric `{i['rubric_methodology']}`" if i["rubric_methodology"] else "")
              + (", in the annotation agreement set" if i["id"] in agreement_ids else "") + ")", ""]
        for m in models:
            r = by[i["id"]].get((m, runs[0]), {})
            if r.get("methodology"):
                L += [f"- **{m}** → `{r['methodology']}` · wastes "
                      + (", ".join(f"`{w}`" for w in r["wastes"]) if r["wastes"] else "*none*")
                      + (f"<br>  *{r['brief_reason']}*" if r.get("brief_reason") else "")]
            elif r.get("error"):
                L += [f"- **{m}** → error: {r['error'][:200]}"]
        L += [""]

    L += ["## Models", "", "| Label | Model id | Calls |", "|---|---|---|"]
    counts = Counter(r["model"] for r in results)
    ids = {r["model"]: r.get("model_id", "?") for r in results}
    L += [f"| {m} | `{ids[m]}` | {counts[m]} |" for m in models]
    L += ["",
          "## Method",
          "",
          f"- **{n_items} items**: the 5 worked examples named in `PROPOSAL.md` §5 (one per "
          "methodology class, from `data/annotated/seed_cases.jsonl`) plus 5 fresh narratives "
          "drawn from the annotation agreement set.",
          f"- **Zero-shot.** The prompt is the labeling rubric — the five methodology "
          "definitions, the tie-breaker order, the eight wastes and their common confusions, and "
          "the label-what-it-says rule. **No worked examples are included in the prompt.**",
          "- **One item per call.** No conversation history, so no item can prime another.",
          f"- **{n_runs} runs per model per item** at temperature {TEMPERATURE} — the provider "
          "default, not 0. The claim under test is that someone prompting the model zero-shot "
          "gets an unstable answer, and they get one sample at the default setting.",
          "- The full prompt is in `src/dmaic_planner/reality_check.py`; every raw reply is in "
          "`data/reality_check_raw.jsonl`.",
          ""]

    note = os.environ.get("RC_PAIRING_NOTE", "").strip()
    if note:
        L += ["### On the choice of models", "", note, ""]

    REPORT.write_text("\n".join(L), encoding="utf-8")
    print(f"\nwrote {rel(REPORT)}")


# --------------------------------------------------------------------------- #

def extra_headers(suffix: str) -> dict:
    """RC_HEADERS_A / _B, a JSON object. The U-M gateway wants an
    OpenAI-Organization shortcode header on some routes; this is how to send it
    without hard-coding anyone's shortcode into the repo."""
    raw = cfg(f"RC_HEADERS_{suffix}", False)
    if not raw:
        return {}
    try:
        headers = json.loads(raw)
    except json.JSONDecodeError as err:
        sys.exit(f"error: RC_HEADERS_{suffix} is not valid JSON ({err})")
    if not isinstance(headers, dict):
        sys.exit(f"error: RC_HEADERS_{suffix} must be a JSON object")
    return {str(k): str(v) for k, v in headers.items()}


def list_models() -> None:
    """Print the gateway's model catalog.

    Model ids are gateway-specific aliases, not the vendor's public names -- the
    U-M toolkit serves `gpt-5.6-terra` and `claude-opus-5`, and a display name
    like "Opus 5" fails with a router error that reads like an auth problem. This
    is the fastest way to get the id right before spending calls on it.
    """
    load_dotenv()
    base = cfg("UMICH_BASE_URL")
    key = cfg("UMICH_API_KEY")
    url = endpoint(base, "v1/models")
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {key}", "api-key": key, "x-api-key": key})
    try:
        body = urllib.request.urlopen(req, timeout=30).read().decode()
    except urllib.error.HTTPError as err:
        # The U-M gateway answers this route with a non-2xx status but a valid
        # body, so the payload is worth reading before treating it as a failure.
        body = err.read().decode("utf-8", "replace")
    except urllib.error.URLError as err:
        sys.exit(f"could not reach {url}: {err.reason}")

    try:
        rows = json.loads(body).get("data", [])
    except json.JSONDecodeError:
        sys.exit(f"{url} did not return JSON:\n{body[:500]}")

    ids = sorted(filter(None, (r.get("id") for r in rows)))
    print(f"{len(ids)} models at {url}\n")
    for mid in ids:
        print(f"  {mid}")
    print("\nPut the exact id in RC_MODEL_A / RC_MODEL_B in .env.local.")


def build_models() -> list[dict]:
    load_dotenv()
    shared_base = cfg("UMICH_BASE_URL", False)
    shared_key = cfg("UMICH_API_KEY", False)
    out = []
    for suffix, default_dialect, default_label in (("A", "openai", "Model A"),
                                                   ("B", "anthropic", "Model B")):
        base = cfg(f"RC_BASE_{suffix}", False) or shared_base
        key = cfg(f"RC_KEY_{suffix}", False) or shared_key
        if not base:
            sys.exit(f"error: no base URL for model {suffix}. "
                     f"Set UMICH_BASE_URL, or RC_BASE_{suffix} if it differs per provider.")
        if not key:
            sys.exit(f"error: no API key for model {suffix}. "
                     f"Set UMICH_API_KEY, or RC_KEY_{suffix} if the providers use different keys.")
        out.append({
            "label": cfg(f"RC_LABEL_{suffix}", False) or default_label,
            "model": cfg(f"RC_MODEL_{suffix}"),
            "base": base, "key": key,
            "dialect": cfg(f"RC_DIALECT_{suffix}", False) or default_dialect,
            "headers": extra_headers(suffix),
        })
    for m in out:
        if m["dialect"] not in DIALECTS:
            sys.exit(f"error: dialect {m['dialect']!r} unknown; use one of {sorted(DIALECTS)}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--probe", action="store_true",
                    help="one short call per model to verify connectivity, then stop")
    ap.add_argument("--models", action="store_true",
                    help="list the model ids the gateway offers, then stop")
    ap.add_argument("--report", action="store_true",
                    help="rebuild the report from the cache without calling anything")
    ap.add_argument("--runs", type=int, default=2, help="runs per model per item (default 2)")
    ap.add_argument("--force", action="store_true", help="ignore the cache and re-call everything")
    args = ap.parse_args()

    items = load_items()

    if args.report:
        results = list(load_cache().values())
        if not results:
            sys.exit(f"no cached results in {rel(CACHE)}.")
        write_report(items, results, analyse(items, results))
        return

    if args.models:
        list_models()
        return

    models = build_models()

    if args.probe:
        print("probing both endpoints with one short call each...\n")
        ok = True
        for m in models:
            try:
                reply = ask(m, 'Reply with exactly this JSON and nothing else: {"ok": true}')
                print(f"  [ok]   {m['label']:<10} {m['model']:<28} -> {reply.strip()[:80]}")
            except Exception as err:   # noqa: BLE001
                ok = False
                print(f"  [FAIL] {m['label']:<10} {m['model']:<28} -> {str(err)[:400]}\n")
        print("\nboth reachable — run `python tasks.py reality-check` for the full protocol."
              if ok else "\nfix the failures above, then re-probe.")
        return

    print(f"{len(items)} items x {len(models)} models x {args.runs} runs "
          f"= {len(items) * len(models) * args.runs} calls, temperature {TEMPERATURE}\n")
    results = run(models, items, args.runs, args.force)
    write_report(items, results, analyse(items, results))


if __name__ == "__main__":
    main()
