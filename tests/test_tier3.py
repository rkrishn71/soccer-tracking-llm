"""Tier 3 (phases of play): ball-third rule, multi-snapshot prompts and images, built items."""
from collections import Counter

import pytest

from src.items import ATTACK, DEFEND, Item
from src.prompts import image_prompt, render_scene, text_prompt
from src.tier3 import BLOCK_OPTIONS, PHASE_OPTIONS, ball_third


def scene(ball_x, direction="+x", L=105.0):
    players = [{"label": f"{ATTACK} 9", "team": ATTACK, "x": 0.0, "y": 0.0},
               {"label": f"{DEFEND} 4", "team": DEFEND, "x": 10.0, "y": 0.0}]
    return {"pitch": {"length_m": L, "width_m": 68.0}, "origin": "centre spot", "units": "metres", "y_up": "",
            "attack_direction": direction, "in_possession": ATTACK, "players": players,
            "ball": {"x": ball_x, "y": 0.0}}


@pytest.mark.parametrize("x,third", [(-30, "own"), (-17, "middle"), (0, "middle"), (17, "middle"), (30, "final")])
def test_ball_third(x, third):
    assert ball_third(scene(x)) == third
    assert ball_third(scene(-x, direction="-x")) == third          # same, mirrored attack direction


def seq_item():
    s = scene(-20.0)
    s["snapshots"] = [{"t_s": t, "players": s["players"], "ball": {"x": -20.0 + t, "y": 0.0}} for t in (0.0, 1.6, 3.2)]
    return Item(item_id="t3-phase-test", tier=3, question_type="attacking_phase", source="test", match_id="m",
                period=1, frame_id=1, scene=s, question="Which phase of play is Blue in?",
                options=dict(PHASE_OPTIONS), answer="A", answer_value="build_up", difficulty={},
                provenance={"rule_text": "Definitions ..."})


def test_sequence_text_prompt_has_three_tables():
    p = text_prompt(seq_item())
    assert p.startswith("You are given 3 snapshots")
    assert p.count("player | x | y") == 3
    assert "Snapshot 1 of 3 (t = 0.0 s)" in p and "Snapshot 3 of 3 (t = 3.2 s)" in p
    assert "F) Quick break" in p
    for leak in ("build_up", "high_block", "skillcorner"):
        assert leak not in p.lower()


def test_sequence_image_prompt_and_render(tmp_path):
    from PIL import Image
    it = seq_item()
    assert "3 snapshots" in image_prompt(it) and " | " not in image_prompt(it)
    render_scene(it, tmp_path / "seq.png")
    assert Image.open(tmp_path / "seq.png").size == (1050, 2160)      # 3 panels x 720 px


# ---------------------------------------------------------------- real data
@pytest.fixture(scope="module")
def built():
    from src.tier3 import build_tier3, load_phases
    return build_tier3(load_phases(), n_block=6, n_phase=6, seed=7)


@pytest.mark.slow
def test_built_items(built):
    from src.tier3 import load_phases
    items, log = built
    assert Counter(i.question_type for i in items) == {"defensive_block": 6, "attacking_phase": 6}
    assert len({i.provenance["phase_key"] for i in items}) == len(items)          # each phase once
    ph = load_phases().set_index("phase_key")
    for it in items:
        row = ph.loc[it.provenance["phase_key"]]
        col = ("team_out_of_possession_phase_type" if it.question_type == "defensive_block"
               else "team_in_possession_phase_type")
        assert it.answer_value == row[col]                                       # label = SkillCorner's
        opts = BLOCK_OPTIONS if it.question_type == "defensive_block" else PHASE_OPTIONS
        assert it.options == opts and it.answer in opts
        lo, hi = it.provenance["phase_frames"]
        assert all(lo <= f <= hi for f in it.provenance["snapshot_frames"])     # snapshots inside the phase
        n = 3 if it.question_type == "attacking_phase" else 1
        assert len(it.provenance["snapshot_frames"]) == n
        assert len(it.scene["players"]) >= 20 and it.scene["ball"] is not None
