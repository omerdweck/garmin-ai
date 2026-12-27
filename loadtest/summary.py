"""Percentiles and tables, used by the driver (in its container) and by run.py (on the host)."""

from collections import Counter, defaultdict


def percentile(values: list, q: float):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def summarize(rows: list, seconds: float) -> dict:
    """rows: (when, name, status, ms). Status 0: no answer. -1: still waiting when the run ended. 429 is a refusal, not a failure."""
    ms = [r[3] for r in rows]
    bad = [r for r in rows if r[2] == 0 or (r[2] >= 400 and r[2] != 429)]
    return {
        "requests": len(rows), "rps": round(len(rows) / seconds, 1) if seconds else None,
        "p50": round(percentile(ms, 0.50) or 0), "p95": round(percentile(ms, 0.95) or 0),
        "p99": round(percentile(ms, 0.99) or 0), "max": round(max(ms, default=0)),
        "errors": len(bad), "error_pct": round(100 * len(bad) / len(rows), 2) if rows else 0,
        "refused_429": sum(1 for r in rows if r[2] == 429),
        "unfinished": sum(1 for r in rows if r[2] == -1),
        "statuses": dict(Counter(str(r[2]) for r in rows)),
    }


def by_name(rows: list) -> list:
    groups = defaultdict(list)
    for row in rows:
        groups[row[1]].append(row[3])
    table = [{"name": n, "requests": len(v), "p50": round(percentile(v, 0.5)), "p95": round(percentile(v, 0.95))} for n, v in groups.items()]
    return sorted(table, key=lambda t: -t["p95"])


def table(headers: list, rows: list) -> str:
    cells = [[str(h) for h in headers]] + [["" if c is None else str(c) for c in r] for r in rows]
    widths = [max(len(r[i]) for r in cells) for i in range(len(headers))]
    lines = ["  ".join(c.rjust(w) if i else c.ljust(w) for i, (c, w) in enumerate(zip(r, widths))) for r in cells]
    return "\n".join([lines[0], "-" * len(lines[0])] + lines[1:])
