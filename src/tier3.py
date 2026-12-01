"""Tier 3: tactical questions graded against SkillCorner's phases-of-play labels.

Two question types (DECISIONS D21-D24):
  3a  defensive_block : "How is Orange defending?" high / medium / low block      - one snapshot
  3b  attacking_phase : "Which phase is Blue in?" build-up ... quick break         - three snapshots

Ground truth is SkillCorner's algorithm, not a measurement (say so in the memo). The two phase labels
come in fixed pairs (build_up<->high_block, create<->medium_block, finish<->low_block, ...), so each
phase is used for at most one item. 'chaotic' and 'set_play' phases are excluded.

Ball-third baseline: SkillCorner's in-possession phases are partly defined by ball location, so a rule
using only the ball's third (own -> build_up/high block, middle -> create/medium, final -> finish/low)
already scores ~67% on blocks. Every item stores whether its label agrees with that rule, and 3a
over-samples items where it does not (those can only be answered by reading the team shapes).

    from src.tier3 import load_phases, build_tier3
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import SKILLCORNER_DIR
from .items import ATTACK, DEFEND, DECIMALS, Item, build_scene, make_item_id
from .load import get_frame, list_matches, load_meta

MIN_DURATION_S = 2.0
MIN_PLAYERS = 20                     # a snapshot needs >= 20 players with a position, plus the ball

BLOCKS = ["high_block", "medium_block", "low_block"]
BLOCK_OPTIONS = {"A": "High block", "B": "Medium block", "C": "Low block"}
BLOCK_LETTER = dict(zip(BLOCKS, "ABC"))
BLOCK_RULE = ("Definitions (out of possession): HIGH BLOCK - the defending team sets up high up the pitch, "
              "near the opponent's goal, to press the build-up. MEDIUM BLOCK - the defending team holds a "
              "compact shape around the middle of the pitch. LOW BLOCK - the defending team drops deep and "
              "defends close to its own goal.")

PHASES = ["build_up", "create", "finish", "direct", "transition", "quick_break"]
PHASE_OPTIONS = dict(zip("ABCDEF", ["Build-up", "Create", "Finish", "Direct play", "Transition", "Quick break"]))
PHASE_LETTER = dict(zip(PHASES, "ABCDEF"))
PHASE_RULE = ("Definitions (in possession): BUILD-UP - organised possession in the team's own third against "
              "an opponent pressing high. CREATE - organised possession in the middle third, trying to break "
              "through a mid block. FINISH - possession in the final third, trying to create or take a shot "
              "against a deep block. DIRECT PLAY - a long ball forward that bypasses midfield. TRANSITION - "
              "possession has just been won and the opponent is not yet organised. QUICK BREAK - a fast "
              "counter-attack straight towards goal after winning the ball.")

BALL_THIRD_BLOCK = {"own": "high_block", "middle": "medium_block", "final": "low_block"}
BALL_THIRD_PHASE = {"own": "build_up", "middle": "create", "final": "finish"}


# ----------------------------------------------------------------------------- phases
def load_phases(match_ids=None) -> pd.DataFrame:
    """All SkillCorner phases with attacking_side ('home'/'away') and frame_end clipped to the period (D8)."""
    parts = []
    for m in match_ids or [x for x in list_matches() if not x.startswith("metrica")]:
        meta = load_meta(m)
        ph = pd.read_csv(SKILLCORNER_DIR / m / f"{m}_phases_of_play.csv").rename(columns={"index": "phase_index"})
        ends = {p["period"]: p["end_frame"] for p in meta["periods"]}
        ph["match"] = str(m)
        ph["attacking_side"] = np.where(ph.team_in_possession_id.astype(str) == meta["teams"]["home"]["team_id"],
                                        "home", "away")
        ph["frame_end"] = np.minimum(ph.frame_end, ph.period.map(ends))
        parts.append(ph)
    ph = pd.concat(parts, ignore_index=True)
    ph["phase_key"] = ph.match + ":" + ph.phase_index.astype(str)
    return ph


def ball_third(scene: dict) -> str | None:
    """Third of the pitch the ball is in, from the attacking team's (Blue's) point of view."""
    if scene["ball"] is None:
        return None
    L = scene["pitch"]["length_m"]
    x = scene["ball"]["x"] * (1 if scene["attack_direction"] == "+x" else -1)
    return "own" if x < -L / 6 else "final" if x > L / 6 else "middle"


def _snapshot(match_id, frame_id, attacking_side, decimals):
    frame = get_frame(match_id, frame_id)
    if (frame.object_type == "player").sum() == 0:
        return None, None
    scene, hidden = build_scene(frame, match_id, attacking_side, orientation="attack_right", decimals=decimals)
    if len(scene["players"]) < MIN_PLAYERS or scene["ball"] is None:
        return None, None
    return scene, hidden


# ----------------------------------------------------------------------------- item builders
def block_item(ph, *, decimals: int = DECIMALS) -> Item | None:
    """3a: one snapshot at the phase midpoint."""
    mid = int((ph.frame_start + ph.frame_end) // 2)
    scene, hidden = _snapshot(ph.match, mid, ph.attacking_side, decimals)
    if scene is None:
        return None
    label = ph.team_out_of_possession_phase_type
    third = ball_third(scene)
    return Item(
        item_id=make_item_id("t3-block", ph.match, ph.phase_index),
        tier=3, question_type="defensive_block", source="skillcorner", match_id=str(ph.match),
        period=int(ph.period), frame_id=mid, scene=scene,
        question=f"{DEFEND} does not have the ball. How is {DEFEND} defending at this moment?",
        options=dict(BLOCK_OPTIONS), answer=BLOCK_LETTER[label], answer_value=label,
        difficulty={"ball_third": third, "agrees_with_ball_third_rule": BALL_THIRD_BLOCK.get(third) == label,
                    "phase_duration_s": float(ph.duration),
                    "orange_length_m": _team_extent(scene, DEFEND, "x"),
                    "orange_deepest_x": _deepest(scene)},
        provenance={"labels": hidden, "phase_key": ph.phase_key, "skillcorner_label": label,
                    "phase_frames": [int(ph.frame_start), int(ph.frame_end)], "snapshot_frames": [mid],
                    "orientation": "attack_right", "decimals": decimals, "include_extrapolated": True,
                    "rule_text": BLOCK_RULE, "ground_truth": "SkillCorner phases-of-play label"},
    )


def phase_item(ph, *, decimals: int = DECIMALS, fractions=(0.1, 0.5, 0.9)) -> Item | None:
    """3b: three snapshots at 10%, 50% and 90% of the phase (avoids the boundary frames)."""
    s, e = int(ph.frame_start), int(ph.frame_end)
    frames = [int(round(s + f * (e - s))) for f in fractions]
    snaps, hidden_all = [], {}
    for fr in frames:
        scene, hidden = _snapshot(ph.match, fr, ph.attacking_side, decimals)
        if scene is None:
            return None
        snaps.append(scene)
        hidden_all.update(hidden)
    fps = 10.0
    mid = snaps[1]
    scene = dict(mid, snapshots=[{"t_s": round((fr - frames[0]) / fps, 1), "players": sc["players"],
                                  "ball": sc["ball"]} for fr, sc in zip(frames, snaps)])
    label = ph.team_in_possession_phase_type
    third = ball_third(mid)
    return Item(
        item_id=make_item_id("t3-phase", ph.match, ph.phase_index),
        tier=3, question_type="attacking_phase", source="skillcorner", match_id=str(ph.match),
        period=int(ph.period), frame_id=frames[1], scene=scene,
        question=(f"{ATTACK} has the ball. Looking at how play develops across the three snapshots, "
                  f"which phase of play is {ATTACK} in?"),
        options=dict(PHASE_OPTIONS), answer=PHASE_LETTER[label], answer_value=label,
        difficulty={"ball_third": third,
                    # only build-up / create / finish are defined by location; None for the others
                    "agrees_with_ball_third_rule": (BALL_THIRD_PHASE.get(third) == label
                                                    if label in BALL_THIRD_PHASE.values() else None),
                    "phase_duration_s": float(ph.duration)},
        provenance={"labels": hidden_all, "phase_key": ph.phase_key, "skillcorner_label": label,
                    "phase_frames": [s, e], "snapshot_frames": frames,
                    "orientation": "attack_right", "decimals": decimals, "include_extrapolated": True,
                    "rule_text": PHASE_RULE, "ground_truth": "SkillCorner phases-of-play label"},
    )


def _team_extent(scene, team, axis):
    v = [p[axis] for p in scene["players"] if p["team"] == team]
    return round(max(v) - min(v), 2) if v else None


def _deepest(scene):
    xs = [p["x"] for p in scene["players"] if p["team"] == DEFEND]
    return round(max(xs), 2) if xs else None


# ----------------------------------------------------------------------------- selection
def build_tier3(phases: pd.DataFrame | None = None, *, n_block: int = 120, n_phase: int = 80,
                disagree_share: float = 0.5, seed: int = 2026) -> tuple[list[Item], pd.DataFrame]:
    """3a: n_block/3 per block, `disagree_share` of them where the label disagrees with the ball-third rule.
    3b: n_phase spread evenly over the 6 phases. Phases >= MIN_DURATION_S; each phase used once."""
    ph = phases if phases is not None else load_phases()
    ph = ph[ph.duration >= MIN_DURATION_S].sample(frac=1.0, random_state=seed)   # random order, fixed seed
    used, log = set(), []

    def fill(rows, make, want, accept=lambda it: True):
        out, tried = [], 0
        for r in rows.itertuples():
            if len(out) >= want:
                break
            if r.phase_key in used:
                continue
            tried += 1
            it = make(r)
            if it is not None and accept(it):
                out.append(it)
                used.add(r.phase_key)
        return out, tried

    items = []
    per_block = n_block // len(BLOCKS)
    for b in BLOCKS:
        rows = ph[ph.team_out_of_possession_phase_type == b]
        n_dis = int(round(per_block * disagree_share))
        dis, t1 = fill(rows, block_item, n_dis, lambda it: not it.difficulty["agrees_with_ball_third_rule"])
        agr, t2 = fill(rows, block_item, per_block - len(dis))
        items += dis + agr
        log.append({"question_type": "defensive_block", "label": b, "disagree": len(dis),
                    "agree": sum(it.difficulty["agrees_with_ball_third_rule"] for it in agr),
                    "selected": len(dis) + len(agr), "phases_tried": t1 + t2})

    base, extra = divmod(n_phase, len(PHASES))
    for k, p in enumerate(PHASES):
        rows = ph[ph.team_in_possession_phase_type == p]
        got, tried = fill(rows, phase_item, base + (1 if k < extra else 0))
        items += got
        log.append({"question_type": "attacking_phase", "label": p, "selected": len(got), "phases_tried": tried})
    return items, pd.DataFrame(log)
