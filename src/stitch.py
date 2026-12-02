"""Stitched promos: 2-3 segments joined by hard cuts (e.g. flash-forward hook -> context -> cliffhanger).

usage: python src/stitch.py 1 50           (each episode on its own)
       python src/stitch.py 1 50 --pairs   (episode n together with n+1, so segments can cross an episode break)
-> OUT/candidates_stitch_{a}-{b}.json, picked up by rank.py together with the single clips.
"""
import json, re, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from llm import chat_json, default_model
from prompts import STITCH
from windows import load, episode_text, span, first_seconds, MIN_D, MAX_D
from pipeline import judge_clips, clip_parts
from config import OUT

MIN_SEG = 2.0   # code accepts a bit less than the 3s the prompt asks for


def build(eps, segs):
    """Validate a list of {start_beat, end_beat} and turn it into one promo. Raises ValueError with a reason the
    model can act on, so the same message is used as repair feedback."""
    if not 2 <= len(segs) <= 3:
        raise ValueError(f"{len(segs)} segments; need 2 or 3")
    parts = []
    for k, sg in enumerate(segs, 1):
        m = re.match(r"E(\d+)-B\d+$", str(sg.get("start_beat", "")))
        if not m or int(m.group(1)) not in eps:
            raise ValueError(f"segment {k}: unknown beat id {sg.get('start_beat')}")
        p = span(eps[int(m.group(1))], sg["start_beat"], sg["end_beat"])   # raises on bad / cross-episode ids
        if p["dur"] < MIN_SEG:
            raise ValueError(f"segment {k} is {p['dur']:.1f}s; each segment needs >= 3s")
        parts.append(p)
    for a in range(len(parts)):
        for b in range(a + 1, len(parts)):
            x, y = parts[a], parts[b]
            if x["episode"] == y["episode"] and min(x["end"], y["end"]) > max(x["start"], y["start"]):
                raise ValueError(f"segments {a + 1} and {b + 1} overlap")
    tot = round(sum(p["dur"] for p in parts), 2)
    if not MIN_D <= tot <= MAX_D:
        segs_s = ", ".join("%.1fs" % p["dur"] for p in parts)
        raise ValueError(f"total duration {tot:.1f}s (segments: {segs_s}); must be 20-60s")
    return {"episode": parts[0]["episode"], "start": parts[0]["start"], "end": parts[-1]["end"],
            "beat_start": parts[0]["beat_start"], "dur": tot, "valid": True,
            "first": parts[0]["first"], "last": parts[-1]["last"],
            "parts": [{k: p[k] for k in ("episode", "start", "end", "dur", "first", "last", "on_shot")} for p in parts],
            "segments": [{"episode": p["episode"], "start": p["start"], "end": p["end"]} for p in parts],
            "key": "|".join(f"{p['first']}..{p['last']}" for p in parts)}


def propose(n, pairs, log):
    eps = {n: load(n)}
    if pairs:
        try:
            eps[n + 1] = load(n + 1)
        except FileNotFoundError:
            pass
    user = "\n\n".join(f"EPISODE {k} LOGLINE: {e['logline']}\nBEATS (id start-end | content):\n{episode_text(e)}"
                       for k, e in eps.items())
    out = []
    for i, pr in enumerate(chat_json(STITCH, user).get("promos", [])):
        entry = {"episode": n, "k": i, "proposed": pr}
        try:
            c = build(eps, pr.get("segments") or [])
        except (ValueError, KeyError, TypeError) as e:
            # one repair round: tell the model exactly what failed
            fb = (f"{user}\n\nYOUR STITCHED PROMO: {json.dumps(pr.get('segments'))}\nPROBLEM (measured by code): {e}\n"
                  "Fix it and return the same JSON with one promo.")
            try:
                fixed = (chat_json(STITCH, fb).get("promos") or [{}])[0]
                c = build(eps, fixed.get("segments") or [])
                pr = {**pr, **{k: v for k, v in fixed.items() if k != "segments"}}
                entry["issue"] = f"{e} -> model repaired"; entry["repaired_by"] = "model"
            except Exception as e2:
                entry["issue"] = f"{e} -> repair failed ({e2}), dropped"; log.append(entry); continue
            log.append(entry)
        ep0 = eps[c["episode"]]
        fs = first_seconds(ep0, c["beat_start"])
        c.update(source="llm:stitch", hook=pr.get("hook", ""), cliffhanger=pr.get("cliffhanger", ""),
                 why=pr.get("why", ""), opening_line=fs[0]["text"] if fs else "",
                 closing_line=clip_parts(c)[-1][1][-1]["text"], model=default_model())
        out.append(c)
    return out


def main():
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    pairs = "--pairs" in sys.argv
    a = int(args[0]); b = int(args[1]) if len(args) > 1 else a
    OUT.mkdir(exist_ok=True)
    log, allc, fails = [], [], 0
    for n in range(a, b + 1):
        try:
            cs = propose(n, pairs, log); fails = 0
        except Exception as e:
            print(f"ep{n:>2}: FAILED {type(e).__name__}: {str(e)[:300]}", flush=True)
            log.append({"episode": n, "issue": f"failed: {e}"}); fails += 1
            if fails >= 3:
                print("3 failures in a row (quota?) - stopping; rerun later, finished calls are cached", flush=True)
                break
            continue
        allc += cs
        print(f"ep{n:>2}: {len(cs)} stitched", flush=True)
    allc = judge_clips(allc, lambda i: f"S{allc[i]['episode']}X{i}", log)
    tag = f"stitch_{a}-{b}" + ("_pairs" if pairs else "")
    (OUT / f"candidates_{tag}.json").write_text(json.dumps(allc, indent=1))
    with open(OUT / f"validation_log_{tag}.jsonl", "w") as f:
        for e in log:
            f.write(json.dumps(e) + "\n")
    print(f"\n{len(allc)} stitched promos -> {OUT}/candidates_{tag}.json; {len(log)} issues logged", flush=True)


if __name__ == "__main__":
    main()
