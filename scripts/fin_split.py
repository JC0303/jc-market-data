"""Puts per-share history on the same share basis as the company's newest filing.

Only the company's own filings are used. After a stock split every later report restates the
periods it shows again, so the same period is on file twice: 132 million shares before, 1,320
million after. That pair gives the exact ratio and the two filing dates between which the basis
changed. A period filed twice with the same count proves the opposite: no split in between.
Nothing is guessed: a figure whose basis cannot be placed gets no factor.

A split after the newest filing is not in the filings yet, so today's price may already be on
another basis than every figure here.
"""
import datetime as dt
import itertools
import math

NEAR_RATIOS = sorted({float(n) for n in range(2, 101)} | {1.0 / n for n in range(2, 251)}
                     | {a / b for a, b in ((3, 2), (4, 3), (5, 4), (6, 5), (5, 2), (5, 3))}
                     | {b / a for a, b in ((3, 2), (4, 3), (5, 4), (6, 5), (5, 2), (5, 3))})
SCALE_LIKE = (10.0, 100.0, 0.1, 0.01)      # also what a wrong decimal looks like: earnings per share must agree
UNCHANGED = 0.03                            # the same period filed again must agree this closely once splits are taken out
NEAREST_DAYS = 460


def _step(v):
    """Rounding of a filed count: 814000000 is only known to the nearest million."""
    n, step = int(abs(v)), 1
    while n and n % 10 == 0 and step < 1_000_000:
        n, step = n // 10, step * 10
    return step


def clean_ratio(old, new):
    if not old or not new or old < 0 or new < 0:
        return None
    r = new / old
    tol = 0.003 + min(0.02, _step(old) / 2 / old + _step(new) / 2 / new)
    best = min(NEAR_RATIOS, key=lambda x: abs(r / x - 1))
    return best if abs(r / best - 1) <= tol else None


def _eps_verdict(old, new, ratio):
    """True: moved with the split. False: it did not. None: too small to tell, or not filed twice."""
    if old is None or new is None:
        return None
    slack = 0.0051 + 0.0051 / ratio + 0.01 * abs(new)
    fits, same = abs(old / ratio - new) <= slack, abs(old - new) <= 0.0051 + 0.0051 / max(ratio, 1) * 2
    return None if fits and same else fits


def _refiled(facts, names):
    """{(concept, start, end): [(filed, accession, value)] in filing order, one per accession}"""
    out = {}
    for c, _, start, end, val, accn, _, filed in facts:
        if c in names and start and val is not None and end <= filed:
            out.setdefault((c, start, end), {})[accn] = (filed, accn, val)
    return {k: sorted(v.values()) for k, v in out.items()}


def split_events(facts, share_names, eps_names):
    """([(ratio, last date on the old basis, first date on the new basis)], [every count filed twice])"""
    shares, eps = _refiled(facts, share_names), _refiled(facts, eps_names)
    eps_by = {}
    for (_, s, e), items in eps.items():
        for _, accn, v in items:
            eps_by.setdefault((s, e, accn), v)
    found = []
    pairs = []
    for (_, s, e), items in shares.items():
        for (d0, a0, v0), (d1, a1, v1) in zip(items, items[1:]):
            if d0 == d1 or not v0 or not v1:
                continue
            pairs.append((d0, a0, v0, d1, a1, v1))
            ratio = clean_ratio(v0, v1)
            if ratio:
                verdict = _eps_verdict(eps_by.get((s, e, a0)), eps_by.get((s, e, a1)), ratio)
                if verdict is not False:
                    found.append((ratio, d0, d1, verdict, (s, e)))
    groups = []
    for ratio, lo, hi, verdict, period in sorted(found, key=lambda x: (x[0], x[2], x[1])):
        for g in groups:
            if g["ratio"] == ratio and max(g["lo"], lo) < min(g["hi"], hi):
                g["lo"], g["hi"] = max(g["lo"], lo), min(g["hi"], hi)
                break
        else:
            g = {"ratio": ratio, "lo": lo, "hi": hi, "sure": False, "periods": set()}
            groups.append(g)
        g["sure"] |= verdict is True
        g["periods"].add(period)
    groups = [g for g in groups if g["sure"] or (len(g["periods"]) >= 2 and g["ratio"] not in SCALE_LIKE)]

    def product(g):     # one long gap that jumps over two or three splits shows their product, not another split
        near = [o["ratio"] for o in groups if o is not g and o["ratio"] != g["ratio"] and o["lo"] < g["hi"] and g["lo"] < o["hi"]]
        return any(abs(math.prod(c) / g["ratio"] - 1) < 0.01 for n in (2, 3) for c in itertools.combinations(near, n))
    events = [(g["ratio"], g["lo"], g["hi"]) for g in groups if not product(g)]
    return sorted(events, key=lambda x: x[2], reverse=True), pairs


def _covered(day, newest, spans):
    """True when the filings themselves show, without a gap, every basis change from `day` to `newest`."""
    at = day
    while at < newest:
        reach = max((hi for lo, hi in spans if lo <= at < hi), default=at)
        if reach == at:
            return False
        at = reach
    return True


def share_factors(facts, share_names, eps_names):
    """{accession: (factor or None, proven)}: how many of today's shares one share in that filing is.
    `proven` = refiled periods link the filing to the newest one without a gap.
    Amended reports (10-K/A) repeat an old basis long after it changed, so they decide nothing."""
    names = set(share_names) | set(eps_names)
    amended = {d[5] for d in facts if d[0] in names and d[6].endswith("/A")}
    facts = [d for d in facts if d[5] not in amended]
    filed = {}
    for c, _, start, end, val, accn, _, day in facts:
        if c in names and start and end <= day:
            filed[accn] = day
    if not filed:
        return {}
    events, pairs = split_events(facts, share_names, eps_names)
    newest = max(filed.values())
    factors = {a: 1.0 for a in filed}
    counts = {}         # accession -> [(period end, count)]
    for c, _, start, end, val, accn, _, day in facts:
        if c in share_names and start and val and end <= day:
            counts.setdefault(accn, []).append((dt.date.fromisoformat(end), val))
    for ratio, lo, hi in events:            # newest split first; earlier rounds are already in `factors`
        side = {a: ratio if d <= lo else 1.0 if d >= hi else None for a, d in filed.items()}
        known = [(e, v * factors[a] * side[a]) for a, items in counts.items()
                 if side[a] and factors[a] for e, v in items]
        limit = min(0.12, (max(ratio, 1 / ratio) - 1) * 0.4)
        for a, s in list(side.items()):
            if s is not None or factors[a] is None or not counts.get(a) or not known:
                continue
            e, v = max(counts[a])           # filed between the two dates: its own share count decides
            near_end, ref = min(known, key=lambda k: abs((k[0] - e).days))
            if abs((near_end - e).days) <= NEAREST_DAYS:
                fits = [x for x in (ratio, 1.0) if abs(v * factors[a] * x / ref - 1) <= limit]
                side[a] = fits[0] if len(fits) == 1 else None
        for a in factors:
            factors[a] = factors[a] * side[a] if factors[a] and side[a] else None
    # The factors must explain every count that was filed twice. Where they do not (a 10% stock dividend, two
    # splits that cannot be told apart, a typing error), nothing filed before that point can be placed.
    spans, broken = [], ""
    for d0, a0, v0, d1, a1, v1 in pairs:
        if factors[a0] and factors[a1] and abs(v1 * factors[a1] / (v0 * factors[a0]) - 1) <= UNCHANGED:
            spans.append((d0, d1))
        else:
            broken = max(broken, d1)
    out = {a: (factors[a], filed[a] >= broken and _covered(filed[a], newest, spans)) for a in filed}
    out.update({a: (1.0, not events and not broken) for a in amended})
    return out


def add_adjusted(rows, picked, factors):
    """Fills split_factor, eps_diluted_adj and diluted_shares_adj. `picked`: {(row number, field): accession}.
    Only figures whose basis the filings prove; the rest stay blank."""
    for i, r in enumerate(rows):
        for f in ("eps_diluted", "diluted_shares"):
            factor, proven = factors.get(picked.get((i, f)), (None, False))
            if f in r and factor and proven:
                r[f + "_adj"] = r[f] * factor if f == "diluted_shares" else r[f] / factor
                r["split_factor"] = factor
