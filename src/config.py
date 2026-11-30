"""Folders, set in .env so two shows never mix. Example for a new show:
    PARSED_DIR=data/parsed_show2  OUT_DIR=outputs_show2  EVAL_DIR=eval_show2
"""
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()
PARSED = Path(os.getenv("PARSED_DIR", "data/parsed"))
OUT = Path(os.getenv("OUT_DIR", "outputs"))
EVAL = Path(os.getenv("EVAL_DIR", "eval"))
