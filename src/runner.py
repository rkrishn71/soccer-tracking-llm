"""Run benchmark items through a model API, one independent call per item, and log everything.

Each call contains only that item's prompt (and image): no history, no system prompt,
extended thinking off by default. Every call is appended to a JSONL log so runs can be resumed and audited
(plan, Phase 4: "log every call: prompt, response, model version, tokens, timestamp").

Library use (the CLI is scripts/run_items.py):
    from src.runner import AnthropicClient, run_items, summarize
    log = run_items(items, AnthropicClient("<model id>"), out_path, formats=("coords",), style="direct")
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd

from .items import Item
from .prompts import IMG_DPI, image_prompt, render_scene, text_prompt

FORMATS = ("coords", "image")
MAX_TOKENS = {"direct": 300, "reason": 4000}


# ----------------------------------------------------------------------------- model clients
class AnthropicClient:
    """Thin wrapper around the Anthropic Messages API. Reads ANTHROPIC_API_KEY from the environment.

    thinking: "disabled" (default; the plan's "answer from the scene" condition), "adaptive" (the model
              decides how much to think), or "default" (send nothing; behaviour depends on the model).
    effort:   optional "low" | "medium" | "high" | "xhigh" | "max" (output_config.effort).
    Note: the current Messages API has no temperature parameter, so sampling can't be pinned to 0.
    Measure answer stability with repeated runs instead (DECISIONS D25).
    """
    provider = "anthropic"

    def __init__(self, model: str, thinking: str = "disabled", effort: str | None = None):
        import anthropic
        self.client = anthropic.Anthropic()
        self.model, self.thinking, self.effort = model, thinking, effort
        self.temperature = None

    def settings(self) -> dict:
        return {"thinking": self.thinking, "effort": self.effort}

    def ask(self, text: str, image_png: bytes | None, max_tokens: int) -> dict:
        content = []
        if image_png is not None:
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                        "data": base64.b64encode(image_png).decode()}})
        content.append({"type": "text", "text": text})
        kw = {}
        if self.thinking in ("disabled", "adaptive"):
            kw["thinking"] = {"type": self.thinking}
        if self.thinking != "disabled":
            max_tokens = max(max_tokens, 16000)          # thinking tokens count toward max_tokens
        if self.effort:
            kw["output_config"] = {"effort": self.effort}
        r = self.client.messages.create(model=self.model, max_tokens=max_tokens,
                                        messages=[{"role": "user", "content": content}], **kw)
        types = [getattr(b, "type", "") for b in r.content]
        return {"text": "".join(b.text for b in r.content if getattr(b, "type", "") == "text"),
                "thinking_blocks": sum(t in ("thinking", "redacted_thinking") for t in types),
                "model_returned": r.model, "stop_reason": r.stop_reason,
                "input_tokens": r.usage.input_tokens, "output_tokens": r.usage.output_tokens}


def list_anthropic_models() -> list[str]:
    import anthropic
    return [m.id for m in anthropic.Anthropic().models.list()]


# ----------------------------------------------------------------------------- parsing
_JSON = re.compile(r"\{[^{}]*\"answer\"[^{}]*\}", re.S)


def parse_answer(text: str, letters) -> tuple[str | None, int | None]:
    """Last {"answer": ..., "confidence": ...} object in the text. Tolerates smart quotes and code fences."""
    t = (text or "").replace("“", '"').replace("”", '"')
    for m in reversed(_JSON.findall(t)):
        try:
            d = json.loads(m)
        except json.JSONDecodeError:
            continue
        a = str(d.get("answer", "")).strip().upper()[:1]
        conf = d.get("confidence")
        try:
            conf = int(round(float(conf))) if conf is not None else None
        except (TypeError, ValueError):
            conf = None
        return (a if a in letters else None), conf
    return None, None


# ----------------------------------------------------------------------------- running
def render_png(item: Item) -> bytes:
    fig = render_scene(item)
    buf = io.BytesIO()
    fig.savefig(buf, dpi=IMG_DPI, format="png")
    plt.close(fig)
    return buf.getvalue()


def _call(item: Item, fmt: str, style: str, client, retries: int = 4) -> dict:
    text = text_prompt(item, style) if fmt == "coords" else image_prompt(item, style)
    png = render_png(item) if fmt == "image" else None
    rec = {"item_id": item.item_id, "tier": item.tier, "question_type": item.question_type,
           "source": item.source, "format": fmt, "style": style,
           "provider": getattr(client, "provider", "?"), "model_requested": client.model,
           **(client.settings() if hasattr(client, "settings") else {}),
           "prompt": text, "image_sha256": hashlib.sha256(png).hexdigest() if png else None,
           "gold": item.answer, "difficulty": item.difficulty}
    for attempt in range(retries):
        t0 = time.time()
        try:
            out = client.ask(text, png, MAX_TOKENS[style])
            rec.update(out, error=None, latency_s=round(time.time() - t0, 2))
            break
        except Exception as e:
            rec.update(text=None, error=f"{type(e).__name__}: {e}", latency_s=round(time.time() - t0, 2))
            code = getattr(e, "status_code", None)
            if code is not None and 400 <= code < 500 and code != 429:
                break                                # bad key / bad model id / bad request: retrying won't help
            time.sleep(2 ** attempt * 5)             # rate limit / overload: back off and retry
    answer, conf = parse_answer(rec.get("text"), list(item.options))
    rec.update(answer=answer, confidence=conf, parsed=answer is not None,
               correct=(answer == item.answer) if answer else False,
               timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    return rec


def _done(out_path: Path) -> set:
    if not out_path.exists():
        return set()
    with open(out_path) as f:
        return {(r["item_id"], r["format"], r["style"]) for r in map(json.loads, f) if r.get("error") is None}


def run_items(items, client, out_path, *, formats=("coords",), style="direct", workers: int = 4,
              progress=True) -> pd.DataFrame:
    """Run every (item, format) pair not already logged without error in out_path. Appends to out_path."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    done = _done(out_path)
    todo = [(it, f) for it in items for f in formats if (it.item_id, f, style) not in done]
    if progress:
        print(f"{len(todo)} calls to make ({len(done)} already logged) -> {out_path}")
    with open(out_path, "a") as fh, ThreadPoolExecutor(workers) as ex:
        for k, rec in enumerate(ex.map(lambda p: _call(p[0], p[1], style, client), todo), 1):
            fh.write(json.dumps(rec) + "\n")
            fh.flush()
            if progress:
                mark = "ERR" if rec["error"] else ("ok " if rec["correct"] else "x  ")
                print(f"  [{k}/{len(todo)}] {mark} {rec['item_id']} {rec['format']} "
                      f"answer={rec['answer']} gold={rec['gold']} conf={rec['confidence']}")
    return load_log(out_path)


def load_log(path) -> pd.DataFrame:
    with open(path) as f:
        return pd.DataFrame([json.loads(l) for l in f if l.strip()])


def summarize(log: pd.DataFrame) -> pd.DataFrame:
    """Accuracy, parse rate, mean confidence, and confidently-wrong count by question type and format."""
    errors = int(log.error.notna().sum())
    ok = log[log.error.isna()].copy()
    if errors:
        print(f"{errors} call(s) failed; first error: {log.error.dropna().iloc[0][:300]}")
    if ok.empty:
        return pd.DataFrame()
    ok["conf_wrong_80"] = (~ok.correct) & (ok.confidence.fillna(0) >= 80)
    g = ok.groupby(["question_type", "format"])
    return pd.DataFrame({"n": g.size(), "accuracy": g.correct.mean().round(3), "parsed": g.parsed.mean().round(3),
                         "mean_confidence": g.confidence.mean().round(1),
                         "confidently_wrong": g.conf_wrong_80.sum(),
                         "output_tokens": g.output_tokens.sum(),
                         "calls_with_thinking": (g.thinking_blocks.apply(lambda x: (x.fillna(0) > 0).sum())
                                                 if "thinking_blocks" in ok else 0)}).reset_index()
