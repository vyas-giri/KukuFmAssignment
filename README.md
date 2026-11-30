# Kuku promo finder

Reads microdrama screenplays and finds 20–60s promo clips (hook in the first 3s, cliffhanger at the cut, makes sense on its own), then ranks them.

## How it works
1. `src/parse.py` (code): screenplay files become numbered **beats** (dialogue, action and sound effects) with start/end seconds. Accepts `m:ss.s` or `h:mm:ss.s`, and any `.txt` with an `EPISODE NUMBER:` line. Clears old parsed episodes first, so two shows never mix.
2. `src/pipeline.py`: per episode:
   - **Propose** (LLM, 1 call): returns up to 3 promos as *beat IDs*. The model never writes timestamps.
   - **Rule candidate** (code, free): the episode's last ~40s, since episodes are written to end on a cliffhanger.
   - **Validate** (code): rejects unknown IDs and converts IDs to real timestamps.
   - **Repair** (LLM, only when needed): a clip outside 20–60s goes back to the model with its measured duration. If the model's fix is still invalid, code trims it as a last resort. Every issue goes to `validation_log_*.jsonl`.
   - **Judge** (LLM, 8 clips per call): a separate, stricter prompt scores each real clip 1–10 on hook (first 3s), cliffhanger (last beat) and standalone clarity. It can be a different model (`LLM_JUDGE_*`). Scores shift ~1 point with batch-mates, so `JUDGE_REPEATS=3` scores each clip in 3 shuffled batches and averages.
3. `src/rank.py` (code): score = 0.35·hook + 0.35·cliff + 0.30·standalone. Removes overlapping duplicates and allows at most 2 per episode in the top 10.
4. `src/eval.py`: two baselines scored by the same judge (random 20–60s windows, and the last 40s of each episode), plus a blind human-label sheet and a report with a Fisher exact test.

LLM responses are cached in `.cache/llm`, so reruns are free.

## Run
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env              # add your key; any OpenAI-compatible endpoint works
python src/parse.py data/episodes # folder containing the episode .txt files
python src/pipeline.py 1 50
python src/rank.py                # -> outputs/promos_ranked.md / .json
python src/eval.py baseline 30    # random-window baseline
python src/eval.py last40         # last-40s-of-episode baseline
python src/eval.py sheet 15       # blind sheet vs random (add 'last40' to compare against that instead)
python src/eval.py score          # -> outputs/eval_report.md
```
To swap the model, change `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL` in `.env`. For a second show, set `PARSED_DIR`, `OUT_DIR` and `EVAL_DIR` (or move `outputs/` aside).

## Limits
- Single continuous segments only. The output already uses a `segments` list, so stitched promos can be added without changing the format.
- Text only: visual hooks are judged from action lines, and cut points follow dialogue/action beats, not camera shots.
- No spoiler or ad-safety check yet.
- The judge is an LLM; its agreement with human labels is reported in `eval_report.md`.
