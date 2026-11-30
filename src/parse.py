import json, re, sys
from pathlib import Path

HEAD = re.compile(r"^\*\*(.+?):\*\*\s*$")
TS = r"(\d+(?::\d+){1,2}(?:\.\d+)?)"   # m:ss.s or h:mm:ss.s
TIME = re.compile(rf"Start:\s*\({TS}\)\s*\|\s*End:\s*\({TS}\)")
SCENE_TS = re.compile(rf"Scene (start|end):\s*{TS}")
NONSPEECH = {"CAMERA", "ACTION", "SOUND FX", "SFX", "MUSIC"}


def _sec(ts):
    """'01:05.2' -> 65.2, '1:01:05.2' -> 3665.2"""
    *rest, s = ts.split(":")
    out = float(s)
    for k, p in enumerate(reversed(rest), 1):
        out += int(p) * 60 ** k
    return out


def parse_episode(path):
    path = Path(path)
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    text = "\n".join(lines)
    m = re.search(r"EPISODE NUMBER:\s*Episode\s*(\d+)", text)
    if m:
        num = int(m.group(1))
    else:   # fall back to the first number in the file name
        fm = re.search(r"(\d+)", path.stem)
        if not fm:
            raise ValueError(f"{path.name}: no 'EPISODE NUMBER:' line and no number in the file name")
        num = int(fm.group(1))
    ep = {"file": path.name, "episode": num, "logline": "", "continuity": "",
          "scenes": [], "blocks": [], "warnings": []}

    scene, cur = None, None

    def flush():
        nonlocal cur
        if cur is not None:
            if cur["start"] is None:
                ep["warnings"].append(f"block without timestamp: {cur['label']}")
            else:
                cur["text"] = " ".join(cur.pop("_t")).strip()
                ep["blocks"].append(cur)
        cur = None

    for raw in lines:
        line = raw.strip()
        if line.startswith("EPISODE LOGLINE:"):
            ep["logline"] = line.split(":", 1)[1].strip(); continue
        if line.startswith("CONTINUITY NOTES:"):
            ep["continuity"] = line.split(":", 1)[1].strip(); continue
        sm = re.match(r"SCENE\s+(\d+)\s*$", line)
        if sm:
            flush(); scene = int(sm.group(1))
            ep["scenes"].append({"scene": scene, "heading": "", "start": None, "end": None}); continue
        if scene is not None and line.startswith("Scene heading:"):
            ep["scenes"][-1]["heading"] = line.split(":", 1)[1].strip(); continue
        st = SCENE_TS.match(line)
        if st and scene is not None:
            ep["scenes"][-1][st.group(1)] = _sec(st.group(2)); continue
        h = HEAD.match(line)
        if h:
            flush()
            cur = {"scene": scene, "label": h.group(1), "start": None, "end": None, "_t": []}
            continue
        if cur is None or not line or line.startswith("---"):
            continue
        t = TIME.search(line)
        if t and cur["start"] is None:
            cur["start"], cur["end"] = _sec(t.group(1)), _sec(t.group(2))
            if cur["end"] < cur["start"]:
                ep["warnings"].append(f"end<start in {cur['label']} @ {cur['start']}")
            continue
        cur["_t"].append(line)
    flush()

    # classify + build numbered beats (camera shots stay in blocks only)
    beats = []
    for b in sorted(ep["blocks"], key=lambda b: (b["start"], b["end"])):
        label = b["label"]
        base = re.sub(r"\s*\(.*$", "", label).strip()
        parens = [p for p in re.findall(r"\(([^()]*)\)", label) if p not in ("O.S.", "V.O.", "O.C.")]
        if base.upper() in NONSPEECH:
            kind, speaker, emo = base.lower().replace(" ", "_"), None, None
        else:
            kind, speaker, emo = "dialogue", base, (parens[-1] if parens else None)
        b.update(kind=kind, speaker=speaker, emotion=emo, text=b["text"].strip('"\u201c\u201d '))
        if kind != "camera":
            beats.append({"kind": kind, "speaker": speaker, "emotion": emo, "text": b["text"],
                          "start": b["start"], "end": b["end"], "scene": b["scene"]})
    beats.sort(key=lambda x: (x["start"], x["end"]))
    for i, bt in enumerate(beats, 1):
        bt["id"] = f"E{num:02d}-B{i:03d}"
    ep["beats"] = beats
    ep["duration"] = max([b["end"] for b in ep["blocks"]] + [s["end"] or 0 for s in ep["scenes"]])
    return ep


def find_episodes(src):
    """Any .txt that looks like an episode: named episode-* or containing an 'EPISODE NUMBER:' line."""
    out = []
    for f in sorted(src.rglob("*.txt")):
        if f.name.lower().startswith("episode") or "EPISODE NUMBER:" in f.read_text(encoding="utf-8", errors="replace")[:2000]:
            out.append(f)
    return out


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    from config import PARSED as out
    src = Path(sys.argv[1] if len(sys.argv) > 1 else "data/episodes")
    files = find_episodes(src)
    if not files:
        sys.exit(f"no episode files found under {src}")
    out.mkdir(parents=True, exist_ok=True)
    stale = list(out.glob("ep*.json"))
    for f in stale:   # never mix two shows: clear the previous parse first
        f.unlink()
    if stale:
        print(f"cleared {len(stale)} old parsed episodes from {out}")
    print(f"found {len(files)} files")
    print("ep  dur(s)  dialog beats scenes  warnings")
    for f in files:
        ep = parse_episode(f)
        (out / f"ep{ep['episode']:02d}.json").write_text(json.dumps(ep, indent=1))
        nd = sum(b["kind"] == "dialogue" for b in ep["beats"])
        print(f"{ep['episode']:>2}  {ep['duration']:>6.1f}  {nd:>6} {len(ep['beats']):>5} {len(ep['scenes']):>6}  {len(ep['warnings'])}")