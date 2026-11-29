#!/usr/bin/env python3
"""Download+ASR Huang wave teach + key preview in locked chronological order."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANI = ROOT / "docs/expert_notes/黃培碩/huang_wave_teach_manifest.json"
WAVE_DIR = ROOT / "data/huang_pei_shuo/wave_teach"
KEY_DIR = ROOT / "data/huang_pei_shuo/key_preview"
LOG = Path("/opt/cursor/artifacts/huang_wave_teach_pipeline.log")


def run(cmd: list[str]) -> int:
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=ROOT).returncode


def ensure(ep: dict, out_dir: Path, prefix: str) -> None:
    date = ep.get("date") or "undated"
    stem = f"{ep['ord']:02d}_{date}_{prefix}"
    mp4 = out_dir / f"{stem}.mp4"
    tr = out_dir / f"{stem}_transcript.txt"
    if not mp4.exists() or mp4.stat().st_size < 1_000_000:
        url = f"https://drive.google.com/uc?id={ep['id']}"
        if run(["gdown", "--fuzzy", url, "-O", str(mp4)]) != 0:
            raise SystemExit(f"FAIL_DL {stem}")
    if not tr.exists() or tr.stat().st_size < 500:
        # teach clips shorter than daily 解盤 — lower char gate
        if (
            run(
                [
                    "python3",
                    "scripts/huang_asr_fast.py",
                    str(mp4),
                    "-o",
                    str(tr),
                    "--min-chars",
                    "1500",
                    "--model",
                    "small",
                ]
            )
            != 0
        ):
            # keep transcript even if gate fails; continue suite
            print(f"WARN_ASR_GATE {stem}", flush=True)
            if not tr.exists() or tr.stat().st_size < 200:
                raise SystemExit(f"FAIL_ASR {stem}")
    print("DONE", stem, "chars", tr.stat().st_size, flush=True)
    LOG.open("a").write(f"DONE {stem} {tr.stat().st_size}\n")


def main() -> None:
    mani = json.loads(MANI.read_text(encoding="utf-8"))
    WAVE_DIR.mkdir(parents=True, exist_ok=True)
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    LOG.open("a").write("START pipeline\n")
    print("FIRST_MUST_BE", mani["wave_teach"][0]["date"], mani["wave_teach"][0]["ep"], flush=True)
    assert mani["wave_teach"][0]["date"] == "20240326"
    assert mani["wave_teach"][0]["ep"] == "教學1"
    for ep in mani["wave_teach"]:
        ensure(ep, WAVE_DIR, ep["ep"])
    print("WAVE_TEACH_PIPELINE_DONE", flush=True)
    for ep in mani["key_preview"]:
        ensure(ep, KEY_DIR, "關鍵")
    print("KEY_PREVIEW_PIPELINE_DONE", flush=True)


if __name__ == "__main__":
    main()
