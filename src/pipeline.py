"""Propose (LLM) + last-40s (rule) -> validate/repair -> judge, per episode.

usage: python src/pipeline.py 50        (one episode)
       python src/pipeline.py 1 50      (range, inclusive)
"""
import json, os, random, re, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from llm import chat_json, default_model
from prompts import PROPOSE, JUDGE, REPAIR
from windows import load, episode_text, span, first_seconds, beat_line, last_window, MIN_D, MAX_D

from config import OUT
W = {"hook": 0.35, "cliffhanger": 0.35, "standalone": 0.30}   # code decides the weighting, not the LLM


def combined(s):
    return round(sum(W[k] * s[k] for k in W), 2)


def fit(ep, s):
    """Last-resort repair by code: extend/trim by whole beats. Can cut the hook (trims the start) or move the cut past
    the cliffhanger (extends the end), which is why repair() asks the model first. The judge re-scores the real clip."""
    ids = [b["id"] for b in ep["beats"]]
    i, j, rep = ids.index(s["first"]), ids.index(s["last"]), False
    while s["dur"] < MIN_D and (j + 1 < len(ids) or i > 0):
        if j + 1 < len(ids): j += 1
        else: i -= 1   # already at the episode's end: keep that cliffhanger, add lead-in before it
        s = span(ep, ids[i], ids[j]); rep = True
    while s["dur"] > MAX_D and i < j:
        i += 1; s = span(ep, ids[i], ids[j]); rep = True
    return s, rep


def clip_beats(ep, c):
    ids = [b["id"] for b in ep["beats"]]
    return ep["beats"][ids.index(c["first"]): ids.index(c["last"]) + 1]


def clip_parts(c):
    """[(episode dict, beats)] per segment. A normal clip has one part; a stitched promo (c['parts']) has 2-3."""
    if "parts" not in c:
        ep = load(c["episode"])
        return [(ep, clip_beats(ep, c))]
    out = []
    for p in c["parts"]:
        ep = load(p["episode"])
        out.append((ep, clip_beats(ep, p)))
    return out


def clip_lines(c):
    """Beat lines of the whole promo; '--- CUT to ... ---' marks a jump in a stitched promo."""
    L = []
    for k, (ep, bs) in enumerate(clip_parts(c)):
        if k:
            L.append(f"--- CUT to ep{ep['episode']} {bs[0]['start']:.1f}s ---")
        L += [beat_line(b) for b in bs]
    return L


def clip_card(c, cid):
    """What the judge reads. Hook window = first 3s from the first beat (a camera-snap lead-in is <=1s of the same
    shot, so the hook is already on screen)."""
    ps = clip_parts(c)
    ep0, bs0 = ps[0]
    first3 = [b for b in first_seconds(ep0, c.get("beat_start", c["start"])) if b in bs0] or bs0[:1]
    head = f"### CLIP {cid} ({c.get('beat_dur', c['dur']):.0f}s)" if len(ps) == 1 else \
           f"### CLIP {cid} ({c['dur']:.0f}s, stitched from {len(ps)} segments with hard cuts)"
    return (head + "\nFIRST 3 SECONDS:\n" + "\n".join(beat_line(b) for b in first3) +
            "\nFULL CLIP:\n" + "\n".join(clip_lines(c)) +
            f"\nLAST BEAT:\n{beat_line(ps[-1][1][-1])}\n")


def judge(items, model=None):
    """items: list of (clip, clip_id). One call for all of them. Returns {clip_id: scores}."""
    user = "\n".join(clip_card(c, cid) for c, cid in items)
    out = chat_json(JUDGE, user, temperature=0.0, model=model, role="judge")
    res = {}
    for s in out.get("scores", []):
        try:
            sc = {k: max(1, min(10, float(s[k]))) for k in W}
        except (KeyError, TypeError, ValueError):
            continue
        sc["problem"] = s.get("problem", "")
        sc["score"] = combined(sc)
        res[re.sub(r"^\s*CLIP\s+", "", str(s.get("clip")), flags=re.I).strip()] = sc   # model sometimes echoes "CLIP E4P8"
    return res


JUDGE_BATCH = 8   # clips per judge call; batching keeps free-tier request counts low


def propose(n, log):
    """1 LLM call: candidate promos for one episode, validated and refit by code."""
    ep = load(n)
    user = f"EPISODE {n} LOGLINE: {ep['logline']}\n\nBEATS (id start-end | content):\n{episode_text(ep)}"
    raw = chat_json(PROPOSE, user).get("promos", [])
    cands, seen = [], set()
    for k, p in enumerate(raw):
        entry = {"episode": n, "k": k, "proposed": p}
        try:
            c = span(ep, p["start_beat"], p["end_beat"])
        except (KeyError, ValueError, TypeError) as e:
            entry["issue"] = f"rejected: {e}"; log.append(entry); continue
        if not c["valid"]:
            before = c["dur"]
            c2 = repair(ep, user, p, c)
            if c2 and c2["valid"]:
                c = c2
                entry["issue"] = f"duration {before:.1f}s out of range -> model repaired to {c['dur']:.1f}s"
                entry["repaired_by"] = "model"
            else:
                c, _ = fit(ep, c)
                entry["issue"] = f"duration {before:.1f}s out of range -> model repair failed, code refit to {c['dur']:.1f}s"
                entry["repaired_by"] = "code"
            if not c["valid"]:
                entry["issue"] += " (still invalid, dropped)"; log.append(entry); continue
        if "issue" in entry:
            log.append(entry)
        if (c["first"], c["last"]) in seen:
            continue
        seen.add((c["first"], c["last"]))
        fs = first_seconds(ep, c["beat_start"])
        c.update(source="llm", hook=p.get("hook", ""), cliffhanger=p.get("cliffhanger", ""), why=p.get("why", ""),
                 segments=[{"episode": n, "start": c["start"], "end": c["end"]}],
                 opening_line=fs[0]["text"] if fs else "", closing_line=clip_beats(ep, c)[-1]["text"],
                 model=default_model())
        cands.append(c)
    # free rule-based candidate: episodes are written to end on a cliffhanger. The judge decides if it beats the LLM's picks.
    lw = last_window(ep)
    if lw["valid"] and (lw["first"], lw["last"]) not in seen:
        fs = first_seconds(ep, lw["beat_start"])
        lw.update(source="rule:last40", hook=fs[0]["text"] if fs else "", cliffhanger=clip_beats(ep, lw)[-1]["text"],
                  why="episode ending (rule-based candidate)", segments=[{"episode": n, "start": lw["start"], "end": lw["end"]}],
                  opening_line=fs[0]["text"] if fs else "", closing_line=clip_beats(ep, lw)[-1]["text"], model=default_model())
        cands.append(lw)
    return cands


def repair(ep, episode_prompt, p, c):
    """1 extra LLM call per out-of-range clip: tell the model the measured duration and let it re-pick beats.
    The model knows which beat is the hook and which is the cliffhanger; code trimming does not."""
    msg = (f"{episode_prompt}\n\nYOUR PICK: {p.get('start_beat')} -> {p.get('end_beat')} "
           f"(hook: {p.get('hook', '')}; cliffhanger: {p.get('cliffhanger', '')})\n"
           f"MEASURED DURATION: {c['dur']:.1f}s (must be 20-60s)")
    try:
        r = chat_json(REPAIR, msg)
        return span(ep, r["start_beat"], r["end_beat"])
    except Exception:
        return None


def judge_clips(clips, idf, log=None):
    """Score clips JUDGE_BATCH per call. With JUDGE_REPEATS=N (default 1) every clip is scored N times, each repeat in a
    differently shuffled batch, and the scores are averaged. Why: a clip's score shifts ~1 point depending on which
    other clips share its batch (measured), so one pass is noisy. score_sd = that clip's spread across repeats."""
    reps = max(1, int(os.getenv("JUDGE_REPEATS", "1")))
    runs = {i: [] for i in range(len(clips))}
    for r in range(reps):
        order = list(range(len(clips)))
        if r:   # repeat 0 keeps the original order (so it reuses the cache); later repeats reshuffle
            random.Random(r).shuffle(order)
        for b in range(0, len(order), JUDGE_BATCH):
            idx = order[b:b + JUDGE_BATCH]
            items = [(clips[i], idf(i)) for i in idx]
            try:
                scores = judge(items)
            except Exception as e:
                print(f"judge repeat {r} batch {b // JUDGE_BATCH}: FAILED {type(e).__name__}: {str(e)[:200]}", flush=True)
                if log is not None: log.append({"issue": f"judge batch failed: {e}"})
                continue
            for i in idx:
                if idf(i) in scores:
                    runs[i].append(scores[idf(i)])
        print(f"judge repeat {r + 1}/{reps} done", flush=True)
    for i, c in enumerate(clips):
        rs = runs[i]
        if not rs:
            if log is not None: log.append({"episode": c["episode"], "issue": f"judge skipped clip {idf(i)}"})
            continue
        j = {k: round(statistics.mean(x[k] for x in rs), 2) for k in W}
        j["problem"] = rs[0].get("problem", "")
        j["score"] = combined(j)
        j["runs"] = len(rs)
        if len(rs) > 1:
            j["score_sd"] = round(statistics.stdev(x["score"] for x in rs), 2)
        c["judge"] = j; c["score"] = j["score"]
    return [c for c in clips if "score" in c]


def judge_all(cands, log):
    return judge_clips(cands, lambda i: f"E{cands[i]['episode']}P{i}", log)


def main():
    a = int(sys.argv[1]); b = int(sys.argv[2]) if len(sys.argv) > 2 else a
    OUT.mkdir(exist_ok=True)
    log, allc, fails = [], [], 0
    for n in range(a, b + 1):
        try:
            cs = propose(n, log); fails = 0
        except Exception as e:
            print(f"ep{n:>2}: FAILED {type(e).__name__}: {str(e)[:300]}", flush=True)
            log.append({"episode": n, "issue": f"failed: {e}"}); fails += 1
            if fails >= 3:
                print("3 failures in a row (quota?) - stopping; rerun later, finished calls are cached", flush=True)
                break
            continue
        allc += cs
        print(f"ep{n:>2}: {len(cs)} candidates", flush=True)
    allc = judge_all(allc, log)
    tag = f"{a}-{b}"
    (OUT / f"candidates_{tag}.json").write_text(json.dumps(allc, indent=1))
    with open(OUT / f"validation_log_{tag}.jsonl", "w") as f:
        for e in log:
            f.write(json.dumps(e) + "\n")
    print(f"\n{len(allc)} promos from {len({c['episode'] for c in allc})} episodes -> outputs/candidates_{tag}.json; "
          f"{len(log)} validation issues logged", flush=True)


if __name__ == "__main__":
    main()
