"""Quality check: tool picks vs two baselines.

python src/eval.py baseline 30      # judge 30 random 20-60s windows                 -> OUT/baseline.json
python src/eval.py last40           # judge "last ~40s of every episode" (rule-based) -> OUT/last40.json
python src/eval.py sheet 15         # blind sheet: top 15 tool + 15 random, shuffled  -> EVAL/label_sheet.md, labels.csv
python src/eval.py sheet 15 last40  # same, but against the last-40s baseline
                                    # fill 'label' with 1 (would post) or 0. Don't open EVAL/key.json.
python src/eval.py score            # -> OUT/eval_report.md
"""
import csv, json, random, statistics, statistics as st, sys
from math import comb
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from windows import load, random_window, beat_line, last_window
from pipeline import judge_clips, clip_lines
from config import OUT, EVAL as EV

rng = random.Random(42)


def ranked():
    return json.loads((OUT / "promos_ranked.json").read_text())


def _judge_list(clips, prefix):
    """Score a list of clips with the same judge (and the same JUDGE_REPEATS) the tool uses."""
    return judge_clips(clips, lambda i: f"{prefix}{i}")


def baseline(n):
    """Random valid 20-60s windows: the 'no intelligence at all' floor."""
    eps = sorted({c["episode"] for c in ranked()})
    picks = []
    while len(picks) < n:
        w = random_window(load(rng.choice(eps)), rng)
        if w: picks.append(w)
    picks = _judge_list(picks, "R")
    (OUT / "baseline.json").write_text(json.dumps(picks, indent=1))
    print(f"random baseline: n={len(picks)} mean judge score {st.mean(w['score'] for w in picks):.2f}")


def last40():
    eps = sorted({c["episode"] for c in ranked()})
    clips = _judge_list([last_window(load(e)) for e in eps], "L")
    (OUT / "last40.json").write_text(json.dumps(clips, indent=1))
    print(f"last-40s baseline: n={len(clips)} mean judge score {st.mean(w['score'] for w in clips):.2f}")


def sheet(n, vs="random"):
    EV.mkdir(parents=True, exist_ok=True)
    tool = [dict(c, src="tool") for c in ranked()[:n]]
    pool = json.loads((OUT / ("baseline.json" if vs == "random" else "last40.json")).read_text())
    base = [dict(w, src=vs) for w in (pool[:n] if vs == "random" else rng.sample(pool, min(n, len(pool))))]
    items = tool + base
    rng.shuffle(items)
    key, rows = {}, []
    L = ["# Blind label sheet", f"For each clip: would you post it as a promo? Mark 1/0 in {EV}/labels.csv.", ""]
    for i, c in enumerate(items, 1):
        cid = f"C{i:02d}"
        key[cid] = {"src": c["src"], "episode": c["episode"], "first": c["first"], "last": c["last"], "score": c["score"]}
        L.append(f"## {cid}  (ep{c['episode']}, {c['dur']:.0f}s)")
        L += clip_lines(c) + [""]
        rows.append({"clip": cid, "label": ""})
    (EV / "label_sheet.md").write_text("\n".join(L))
    (EV / "key.json").write_text(json.dumps(key, indent=1))
    with open(EV / "labels.csv", "w", newline="") as f:
        w = csv.DictWriter(f, ["clip", "label"]); w.writeheader(); w.writerows(rows)
    print(f"{len(items)} clips (tool vs {vs}) -> {EV}/label_sheet.md; label {EV}/labels.csv")


def fisher_one_sided(a, n1, b, n2):
    """P(tool gets >= a 'posts' by chance | same total posts). Small p = tool really is better."""
    K, N = a + b, n1 + n2
    return sum(comb(n1, x) * comb(n2, K - x) for x in range(a, min(n1, K) + 1)) / comb(N, K)


def _stats(name, xs):
    s = [x["score"] for x in xs]
    f = lambda k: st.mean(x["judge"][k] for x in xs)
    return (f"| {name} | {len(s)} | {st.mean(s):.2f} | {f('hook'):.2f} | {f('cliffhanger'):.2f} | "
            f"{f('standalone'):.2f} | {sum(v >= 6 for v in s) / len(s):.0%} |")


def score():
    tool = ranked()
    sds = [c["judge"]["score_sd"] for c in tool if "score_sd" in c["judge"]]
    R = ["# Evaluation report", "", "## Judge scores (automatic; same LLM judge for every row)", "",
         (f"Each clip scored {tool[0]['judge'].get('runs', 1)}x in shuffled batches and averaged; "
          f"mean spread of one clip's score across repeats (SD) = {statistics.mean(sds):.2f}." if sds else
          "Each clip scored once (JUDGE_REPEATS=1)."), "",
         "| Set | n | Mean | Hook | Cliff | Standalone | Share >= 6 |", "|---|---|---|---|---|---|---|",
         _stats("Tool, top 15", tool[:15]), _stats("Tool, all picks", tool)]
    st_ = [c for c in tool if c.get("source") == "llm:stitch"]
    if st_:
        R.append(_stats("Tool, stitched promos only", st_))
        R.append(_stats("Tool, single clips only", [c for c in tool if c.get("source") != "llm:stitch"]))
    if (OUT / "baseline.json").exists():
        R.append(_stats("Random 20-60s windows", json.loads((OUT / "baseline.json").read_text())))
    if (OUT / "last40.json").exists():
        l40 = json.loads((OUT / "last40.json").read_text())
        R.append(_stats("Last ~40s of each episode", l40))
        best = {}
        for c in tool:
            if c.get("source", "llm") != "llm":   # compare the LLM's picks only, not the rule clip itself
                continue
            best[c["episode"]] = max(best.get(c["episode"], 0), c["score"])
        pairs = [(best[w["episode"]], w["score"]) for w in l40 if w["episode"] in best]
        win = sum(a > b for a, b in pairs); tie = sum(a == b for a, b in pairs)
        R += ["", f"Per episode, the LLM's best pick vs that episode's last 40s: tool wins {win}, ties {tie}, "
                  f"loses {len(pairs) - win - tie} (of {len(pairs)})."]
    cuts = [ok for c in tool for p in c.get("parts", [c]) for ok in p.get("on_shot", [])]
    if cuts:
        R += ["", f"Cut points on a camera-shot boundary: {sum(cuts)}/{len(cuts)} = {sum(cuts) / len(cuts):.0%} "
                  f"(the rest would cut mid-shot or clip a neighbouring line, so they stay on the beat)."]
    if st_:
        R.append(f"Stitched promos in the top 15: {sum(c.get('source') == 'llm:stitch' for c in tool[:15])}.")
    if (EV / "key.json").exists() and (EV / "labels.csv").exists():
        key = json.loads((EV / "key.json").read_text())
        labels = {r["clip"]: r["label"].strip() for r in csv.DictReader(open(EV / "labels.csv"))}
        lab = {c: int(v) for c, v in labels.items() if v in ("0", "1")}
        if lab:
            srcs = sorted({k["src"] for k in key.values()}, key=lambda s: s != "tool")
            R += ["", "## Blind human labels (would I post this? 1/0)"]
            got = {}
            for s in srcs:
                xs = [lab[c] for c in lab if key[c]["src"] == s]
                got[s] = (sum(xs), len(xs))
                R.append(f"- {s}: {sum(xs)}/{len(xs)} = {sum(xs) / max(1, len(xs)):.0%}")
            other = [s for s in srcs if s != "tool"]
            if "tool" in got and other:
                (a, n1), (b, n2) = got["tool"], got[other[0]]
                R.append(f"- Fisher exact test, one-sided (tool better than {other[0]}): p = {fisher_one_sided(a, n1, b, n2):.3f}")
            agree = [int(key[c]["score"] >= 6) == lab[c] for c in lab]
            R.append(f"- Judge (score>=6) agrees with human on {sum(agree)}/{len(agree)} = {sum(agree) / len(agree):.0%}")
            R += ["", "## Disagreements (inspect these for failure modes)"]
            for c in sorted(lab):
                k = key[c]
                if int(k["score"] >= 6) != lab[c]:
                    R.append(f"- {c}: {k['src']} ep{k['episode']} {k['first']}..{k['last']} judge {k['score']:.1f}, human {lab[c]}")
    (OUT / "eval_report.md").write_text("\n".join(R) + "\n")
    print("\n".join(R))


if __name__ == "__main__":
    a = sys.argv[1:]
    {"baseline": lambda: baseline(int(a[1]) if len(a) > 1 else 30),
     "last40": last40,
     "sheet": lambda: sheet(int(a[1]) if len(a) > 1 else 15, a[2] if len(a) > 2 else "random"),
     "score": score}[a[0]]()
