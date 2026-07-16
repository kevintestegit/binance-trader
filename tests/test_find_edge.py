"""Edge-sweep ranking tests (no network)."""

from __future__ import annotations

from scripts.find_edge import rank_edge_results


def test_rank_edge_picks_positive_with_trades():
    results = [
        {"symbol": "AAAUSDT", "interval": "1h", "trades": 4, "total_return_pct": "0.88"},
        {"symbol": "BBBUSDT", "interval": "1h", "trades": 0, "total_return_pct": "5.00"},
        {"symbol": "CCCUSDT", "interval": "1h", "trades": 5, "total_return_pct": "-1.20"},
        {"symbol": "DDDUSDT", "interval": "1h", "trades": 2, "total_return_pct": "0.50"},
    ]
    ranked = rank_edge_results(results, min_trades=3)
    assert [r["symbol"] for r in ranked] == ["AAAUSDT"]
    # BBB has no trades, CCC negative, DDD below min_trades
    assert all(r["trades"] >= 3 and float(r["total_return_pct"]) > 0 for r in ranked)


def test_rank_edge_empty_when_none_qualify():
    results = [
        {"symbol": "X", "interval": "1h", "trades": 1, "total_return_pct": "2.0"},
        {"symbol": "Y", "interval": "1h", "trades": 4, "total_return_pct": "-0.5"},
    ]
    assert rank_edge_results(results, min_trades=3) == []
