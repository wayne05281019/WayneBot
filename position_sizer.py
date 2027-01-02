# -*- coding: utf-8 -*-
"""台股限損口數純試算：零 I/O、零 DB、零外網。"""
from __future__ import annotations

import math
from typing import Any, Dict

KINDS = ("stock", "etf", "daytrade")
TAX_RATE = {"stock": 0.003, "etf": 0.001, "daytrade": 0.0015}
FEE_RATE = 0.001425
LOT_SHARES = 1000
ODD_CAP = 999
# 台股現股當沖只限整張，盤中零股不得當沖。
WHOLE_LOT_ONLY_KINDS = ("daytrade",)
WHOLE_LOT_ONLY_REASON = "單張預估風險超過限損上限，現股當沖不支援零股"


def calculate_position_size(max_loss_twd: float, entry_px: float, defense_px: float, *,
                            kind: str = "stock", fee_discount: float = 1.0,
                            min_fee: int = 20, odd_min_fee: int = 1) -> Dict[str, Any]:
    if float(max_loss_twd) <= 0:
        raise ValueError("max_loss_twd must be > 0")
    if float(entry_px) <= 0:
        raise ValueError("entry_px must be > 0")
    if float(defense_px) <= 0:
        raise ValueError("defense_px must be > 0")
    if float(entry_px) == float(defense_px):
        raise ValueError("entry_px and defense_px must differ")
    if not (0.0 <= float(fee_discount) <= 1.0):
        raise ValueError("fee_discount must be between 0 and 1")
    if int(min_fee) < 0:
        raise ValueError("min_fee must be >= 0")
    if int(odd_min_fee) < 0:
        raise ValueError("odd_min_fee must be >= 0")
    if kind not in KINDS:
        raise ValueError("kind must be stock, etf, or daytrade")

    entry = float(entry_px)
    defense = float(defense_px)
    cap = float(max_loss_twd)
    discount = float(fee_discount)
    tax_rate = TAX_RATE[kind]
    direction = "long" if entry > defense else "short"
    price_diff = abs(entry - defense)
    floor_lot, floor_odd = int(min_fee), int(odd_min_fee)
    whole_lots_only = kind in WHOLE_LOT_ONLY_KINDS

    def costs(shares: int, odd: bool):
        floor_fee = floor_odd if odd else floor_lot
        buy_notional = (defense if direction == "short" else entry) * shares
        sell_notional = (entry if direction == "short" else defense) * shares

        def fee(notional: float) -> int:
            return max(int(math.floor(notional * FEE_RATE * discount)), floor_fee)

        buy_fee = fee(buy_notional)
        sell_fee = fee(sell_notional)
        sell_tax = int(math.floor(sell_notional * tax_rate))
        roundtrip = buy_fee + sell_fee + sell_tax
        price_risk = price_diff * shares
        return buy_fee, sell_fee, sell_tax, roundtrip, price_risk, price_risk + roundtrip

    share_cap = int(cap // price_diff) if price_diff else 0

    def max_lots(hi: int) -> int:
        best, lo = 0, 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if costs(mid * LOT_SHARES, False)[5] <= cap:
                best, lo = mid, mid + 1
            else:
                hi = mid - 1
        return best

    def max_odd(hi: int) -> int:
        if whole_lots_only:
            return 0
        best, lo = 0, 1
        hi = min(hi, ODD_CAP)
        while lo <= hi:
            mid = (lo + hi) // 2
            if costs(mid, True)[5] <= cap:
                best, lo = mid, mid + 1
            else:
                hi = mid - 1
        return best

    def empty() -> Dict[str, Any]:
        return {
            "kind": kind, "direction": direction, "entry_px": entry, "defense_px": defense,
            "max_loss_twd": cap, "fee_discount": discount, "tax_rate": tax_rate,
            "lots": 0, "odd_shares": 0, "total_shares": 0, "is_odd_lot_only": not whole_lots_only,
            "position_notional_twd": 0.0, "buy_fee": 0, "sell_fee": 0, "sell_tax": 0,
            "roundtrip_cost": 0, "price_risk_twd": 0.0, "actual_risk": 0.0,
            **({"reason": WHOLE_LOT_ONLY_REASON} if whole_lots_only else {}),
        }

    lots = max_lots(share_cap // LOT_SHARES) if share_cap >= LOT_SHARES else 0
    odd_shares = 0 if lots else max_odd(share_cap)
    total = lots * LOT_SHARES if lots else odd_shares
    odd_only = lots == 0
    if total <= 0:
        return empty()

    buy_fee, sell_fee, sell_tax, roundtrip, price_risk, actual = costs(total, odd_only)
    while total > 0 and actual > cap:
        if lots:
            lots -= 1
            odd_shares = 0
            total = lots * LOT_SHARES
            odd_only = False
            if lots == 0:
                odd_shares = max_odd(share_cap)
                total = odd_shares
                odd_only = True
        else:
            total -= 1
            odd_shares = total
        if total <= 0:
            return empty()
        buy_fee, sell_fee, sell_tax, roundtrip, price_risk, actual = costs(total, odd_only)

    return {
        "kind": kind, "direction": direction, "entry_px": entry, "defense_px": defense,
        "max_loss_twd": cap, "fee_discount": discount, "tax_rate": tax_rate,
        "lots": int(lots), "odd_shares": int(odd_shares), "total_shares": int(total),
        "is_odd_lot_only": bool(odd_only),
        "position_notional_twd": round(entry * total, 2),
        "buy_fee": int(buy_fee), "sell_fee": int(sell_fee), "sell_tax": int(sell_tax),
        "roundtrip_cost": int(roundtrip), "price_risk_twd": float(price_risk),
        "actual_risk": float(actual),
    }
