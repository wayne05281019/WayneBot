#!/usr/bin/env python3
"""Validate Huang standard film cards against schema required_fields."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "docs/expert_notes/黃培碩/huang_film_card_schema.json"
CARDS = ROOT / "docs/expert_notes/黃培碩/huang_film_cards"


def main() -> int:
    schema = json.loads(SCHEMA.read_text())
    req = schema["required_fields"]
    files = sorted(p for p in CARDS.glob("*.json") if p.name != "_index.json")
    bad = []
    alone_ok = 0
    for fp in files:
        c = json.loads(fp.read_text())
        missing = [k for k in req if k not in c]
        if missing:
            bad.append((fp.name, f"missing:{missing}"))
            continue
        eb = c.get("entry_band") or {}
        if not isinstance(eb, dict) or "lo_rule" not in eb or "hi_rule" not in eb:
            bad.append((fp.name, "entry_band malformed"))
            continue
        yg = c.get("yonghuo_gate") or {}
        for k in ("blind_field", "how_calc", "how_score", "alone_ok"):
            if k not in yg:
                bad.append((fp.name, f"yonghuo_gate missing {k}"))
                break
        else:
            if c.get("usable_alone") and yg.get("alone_ok"):
                alone_ok += 1
            # soft: talking retrace without band algorithm
            phase = c.get("wakeup_or_phase")
            if phase in ("w2_sweet", "w4_to_w5", "gimme_ext3", "wakeup"):
                if eb.get("source") == "na" and "na" in str(eb.get("lo_rule", "")).lower():
                    # wakeup may have turn_on without price yet — warn only for w2/w4/gimme
                    if phase != "wakeup":
                        bad.append((fp.name, f"phase={phase} needs real entry_band source"))
    print(f"cards={len(files)} alone_ok={alone_ok} bad={len(bad)}")
    for name, why in bad:
        print(f"FAIL {name}: {why}")
    if len(files) < 20:
        print(f"FAIL expected >=20 cards, got {len(files)}")
        return 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
