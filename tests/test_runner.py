"""Runner: answer parsing, logging, resume and scoring - with a fake client (no API calls)."""
import json

import pytest

from src.items import ATTACK, DEFEND, Item
from src.runner import load_log, parse_answer, run_items, summarize


@pytest.mark.parametrize("text,expected", [
    ('{"answer": "A", "confidence": 88}', ("A", 88)),
    ("thinking...\nB is right.\n{\"answer\": \"B\", \"confidence\": 70.4}", ("B", 70)),
    ("```json\n{\"answer\":\"c\",\"confidence\":\"95\"}\n```", ("C", 95)),
    ("{“answer”: “A”, “confidence”: 96}", ("A", 96)),                     # smart quotes (as pasted from chat)
    ('{"answer": "A", "confidence": 1}\nfinal: {"answer": "B", "confidence": 2}', ("B", 2)),   # last wins
    ('{"answer": "Z", "confidence": 50}', (None, 50)),                     # not an option
    ("I think it's offside.", (None, None)),
])
def test_parse_answer(text, expected):
    assert parse_answer(text, ["A", "B", "C"]) == expected


def item(k, gold):
    sc = {"pitch": {"length_m": 105.0, "width_m": 68.0}, "origin": "centre spot", "units": "metres", "y_up": "",
          "attack_direction": "+x", "in_possession": ATTACK,
          "players": [{"label": "Blue 9", "team": ATTACK, "x": 1.0, "y": 0.0},
                      {"label": "Orange 4", "team": DEFEND, "x": 2.0, "y": 0.0}],
          "ball": {"x": 0.0, "y": 0.0}}
    return Item(item_id=f"t-{k}", tier=1, question_type="offside", source="test", match_id="m", period=1,
                frame_id=k, scene=sc, question="Q?", options={"A": "yes", "B": "no"}, answer=gold,
                answer_value=gold == "A", difficulty={"abs_margin_m": 0.1 * k}, provenance={})


class FakeClient:
    provider, model, temperature = "fake", "fake-1", 0.0

    def __init__(self, fail_first=0):
        self.calls, self.fail_first = [], fail_first

    def ask(self, text, image_png, max_tokens):
        self.calls.append((text, image_png is not None))
        if len(self.calls) <= self.fail_first:
            raise RuntimeError("overloaded")
        return {"text": '{"answer": "A", "confidence": 90}', "model_returned": "fake-1-20260101",
                "stop_reason": "end_turn", "input_tokens": 100, "output_tokens": 10}


def test_run_log_resume_and_summary(tmp_path, monkeypatch):
    monkeypatch.setattr("src.runner.time.sleep", lambda s: None)
    items = [item(1, "A"), item(2, "B"), item(3, "A")]
    out = tmp_path / "run.jsonl"
    c = FakeClient()
    log = run_items(items, c, out, formats=("coords", "image"), workers=2, progress=False)
    assert len(log) == 6 and len(c.calls) == 6
    assert sum(has_img for _, has_img in c.calls) == 3                     # image only for the image format
    assert log.correct.sum() == 4                                           # always answers A; golds A,B,A x2
    rec = json.loads(out.read_text().splitlines()[0])
    for key in ("prompt", "model_returned", "input_tokens", "timestamp", "gold", "difficulty"):
        assert key in rec
    # resume: nothing new to do
    c2 = FakeClient()
    run_items(items, c2, out, formats=("coords", "image"), progress=False)
    assert c2.calls == []
    s = summarize(load_log(out))
    row = s[(s.question_type == "offside") & (s.format == "coords")].iloc[0]
    assert row.n == 3 and row.accuracy == pytest.approx(2 / 3, abs=1e-3) and row.confidently_wrong == 1


def test_retry_then_success(tmp_path, monkeypatch):
    monkeypatch.setattr("src.runner.time.sleep", lambda s: None)
    c = FakeClient(fail_first=2)
    log = run_items([item(1, "A")], c, tmp_path / "r.jsonl", workers=1, progress=False)
    assert len(c.calls) == 3 and log.error.isna().all() and log.correct.all()
