"""Indian equity-delivery transaction costs, itemized per fill.

Rates come from CostConfig (defaults: Dhan delivery tariff). Rounding follows the
broker note: STT and stamp duty to the nearest rupee, other charges to 2 decimals.
GST (18%) applies to brokerage + exchange transaction charges + SEBI fee + IPFT,
and to DP charges. STT and stamp duty are not subject to GST.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from backend.core.config import CostConfig

COST_FIELDS = ["brokerage", "stt", "exchange_txn", "sebi_fee", "ipft", "stamp_duty", "dp_charge", "gst"]


@dataclass(frozen=True)
class CostBreakdown:
    brokerage: float = 0.0
    stt: float = 0.0
    exchange_txn: float = 0.0
    sebi_fee: float = 0.0
    ipft: float = 0.0
    stamp_duty: float = 0.0
    dp_charge: float = 0.0
    gst: float = 0.0

    @property
    def total(self) -> float:
        return round(sum(getattr(self, f) for f in COST_FIELDS), 2)

    def as_dict(self) -> dict[str, float]:
        d = asdict(self)
        d["total"] = self.total
        return d


def _r2(x: float) -> float:
    return round(x + 0.0, 2)


def _rupee(x: float, enabled: bool) -> float:
    # Round half up to nearest rupee (avoid banker's rounding).
    return float(int(x + 0.5)) if enabled else _r2(x)


def compute_costs(side: str, trade_value: float, cfg: CostConfig) -> CostBreakdown:
    """Costs for one executed order of `trade_value` rupees on `side` ('buy'|'sell')."""
    if side not in ("buy", "sell"):
        raise ValueError("side must be 'buy' or 'sell'")
    if trade_value < 0:
        raise ValueError("trade_value must be >= 0")
    if trade_value == 0:
        return CostBreakdown()

    m = cfg.multiplier
    brokerage = trade_value * cfg.brokerage_pct
    if cfg.brokerage_max_per_order > 0:
        brokerage = min(brokerage, cfg.brokerage_max_per_order)
    brokerage = _r2(brokerage * m)

    stt_rate = cfg.stt_buy_pct if side == "buy" else cfg.stt_sell_pct
    stt = _rupee(trade_value * stt_rate * m, cfg.round_stt_stamp_to_rupee)
    exchange = _r2(trade_value * cfg.exchange_txn_pct * m)
    sebi = _r2(trade_value * cfg.sebi_fee_pct * m)
    ipft = _r2(trade_value * cfg.ipft_pct * m)
    stamp = _rupee(trade_value * cfg.stamp_duty_buy_pct * m, cfg.round_stt_stamp_to_rupee) if side == "buy" else 0.0
    dp = _r2(cfg.dp_charge_per_sell * m) if side == "sell" else 0.0
    gst = _r2((brokerage + exchange + sebi + ipft + dp) * cfg.gst_pct)

    return CostBreakdown(
        brokerage=brokerage,
        stt=stt,
        exchange_txn=exchange,
        sebi_fee=sebi,
        ipft=ipft,
        stamp_duty=stamp,
        dp_charge=dp,
        gst=gst,
    )


def estimate_round_trip_pct(trade_value: float, cfg: CostConfig) -> float:
    """Total buy+sell cost as a fraction of trade value (ignores price change)."""
    if trade_value <= 0:
        return 0.0
    return (compute_costs("buy", trade_value, cfg).total + compute_costs("sell", trade_value, cfg).total) / trade_value
