import json, random
from pathlib import Path
from config import PARSED

MIN_D, MAX_D = 20.0, 60.0


def load(n, root=None):
    return json.loads(Path(root or PARSED, f"ep{n:02d}.json").read_text())


def beat_line(b):
    who = f"{b['speaker']} ({b['emotion']}): " if b["kind"] == "dialogue" and b["emotion"] else \
          f"{b['speaker']}: " if b["kind"] == "dialogue" else f"[{b['kind']}] "
    txt = f'"{b["text"]}"' if b["kind"] == "dialogue" else b["text"]
    return f"{b['id']} {b['start']:.1f}-{b['end']:.1f}s | {who}{txt}"


def episode_text(ep):
    """What the LLM reads: numbered beats only. It answers with beat IDs, never timestamps."""
    return "\n".join(beat_line(b) for b in ep["beats"])


SNAP_IN, SNAP_OUT = 1.0, 1.5   # max seconds a cut may move to reach a camera-shot boundary
TALK = ("dialogue", "sound_fx")    # beats whose audio must never be cut mid-way


def shots(ep):
    """Camera shots from the screenplay (CAMERA blocks). Empty if the script has none."""
    return sorted(({"start": b["start"], "end": b["end"]} for b in ep["blocks"] if b["kind"] == "camera"),
                  key=lambda x: x["start"])


def snap(ep, i, j, s, e):
    """Move the cut points out to the camera-shot boundaries around beats i..j, so the clip never cuts mid-shot.
    The in-point moves back to the start of the shot holding the first beat (<= SNAP_IN s, so the hook is still on
    screen in the first 3s); the out-point moves forward to the end of the shot holding the last beat (<= SNAP_OUT s).
    A move is skipped if it would let a fragment of a neighbouring line/sound into the clip. Returns (s, e, s_ok, e_ok)."""
    sh = shots(ep)
    if not sh:
        return s, e, False, False
    bs = ep["beats"]
    s2, e2 = s, e
    a = next((x for x in sh if x["start"] <= s + 1e-6 < x["end"]), None)
    if a and s - a["start"] <= SNAP_IN and not any(b["kind"] in TALK and b["end"] > a["start"] + 0.05 for b in bs[:i]):
        s2 = a["start"]
    z = next((x for x in sh if x["start"] < e - 1e-6 <= x["end"]), None)
    if z and z["end"] - e <= SNAP_OUT and not any(b["kind"] in TALK and b["start"] < z["end"] - 0.05 for b in bs[j + 1:]):
        e2 = z["end"]
    on = lambda t, k: any(abs(x[k] - t) < 0.05 for x in sh)
    return s2, e2, on(s2, "start"), on(e2, "end")


def span(ep, first_id, last_id):
    """Convert an LLM's (start_beat, end_beat) into real timestamps. Raises on hallucinated IDs.
    beat_start/beat_end = the content; start/end = the actual cut points after snapping to camera shots."""
    idx = {b["id"]: i for i, b in enumerate(ep["beats"])}
    for x in (first_id, last_id):
        if x not in idx:
            raise ValueError(f"unknown beat id {x}")
    i, j = idx[first_id], idx[last_id]
    if i > j:
        raise ValueError("start beat after end beat")
    bs = ep["beats"][i]["start"]
    be = max(b["end"] for b in ep["beats"][i:j + 1])
    s, e, s_ok, e_ok = snap(ep, i, j, bs, be)
    d = e - s
    return {"episode": ep["episode"], "start": s, "end": e, "dur": round(d, 2),
            "beat_start": bs, "beat_end": be, "beat_dur": round(be - bs, 2), "on_shot": [s_ok, e_ok],
            "valid": MIN_D <= d <= MAX_D, "first": first_id, "last": last_id}


def first_seconds(ep, start, n=3.0):
    """Beats inside the first n seconds of a clip: what the hook is judged on."""
    return [b for b in ep["beats"] if start <= b["start"] < start + n]


def all_windows(ep, min_d=MIN_D, max_d=MAX_D):
    """Every valid 20-60s window starting/ending on a dialogue or action beat. Used for the random baseline."""
    core = [b for b in ep["beats"] if b["kind"] in ("dialogue", "action")]
    out = []
    for i, s in enumerate(core):
        for e in core[i:]:
            if min_d <= e["end"] - s["start"] <= max_d:
                out.append(span(ep, s["id"], e["id"]))
    return out


def random_window(ep, rng=random):
    w = all_windows(ep)
    return rng.choice(w) if w else None


def last_window(ep, secs=40.0):
    """Rule-based promo: the last ~40s of the episode, ending on its final dialogue/action beat.
    Microdrama episodes are written to end on a cliffhanger, so this is the 'obvious editor shortcut' to beat."""
    core = [b for b in ep["beats"] if b["kind"] in ("dialogue", "action")]
    end_b = core[-1]
    end = max(b["end"] for b in ep["beats"] if b["start"] <= end_b["start"])
    start_b = next((b for b in core if b["start"] >= end - secs), core[0])
    w = span(ep, start_b["id"], end_b["id"])
    i = core.index(start_b)
    while w["dur"] < MIN_D and i > 0:   # very short final scene: reach back further
        i -= 1; w = span(ep, core[i]["id"], end_b["id"])
    return w


if __name__ == "__main__":
    for n in (1, 25, 50):
        ep = load(n)
        print(f"ep{n}: {len(ep['beats'])} beats, {len(all_windows(ep))} valid windows")
    ep = load(50)
    print(episode_text(ep)[:900])