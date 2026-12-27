"""Basketball market modelling, outcome comparison, refund resolution, and settlement helpers.

Unlike football (where scores fit in a small 4D grid), basketball scores reach 100+ points per team.
Each modelled pick in basketball is represented on its natural 1D integer domain:
  - 'diff'  (Home - Away) over [-60, +60]   (121 bits)
  - 'total' (Home + Away) over [0, 350]     (351 bits)
  - 'home'  (Home score)  over [0, 200]     (201 bits)
  - 'away'  (Away score)  over [0, 200]     (201 bits)
  - 'parity' (even/odd)   over {0, 1}       (2 bits)

Every pick carries (scope, metric, win_mask, push_mask), supporting exact safer/riskier
alternatives, contradiction checks, and refund resolution (for whole-point spreads & totals).
"""
from __future__ import annotations

import re
from functools import lru_cache

FAMILIES = ["lines", "totals", "halves", "quarters"]
MAIN_FAMILIES = FAMILIES

_DIFF_MIN, _DIFF_MAX = -60, 60
_TOT_MAX = 350
_TEAM_MAX = 200

_DIFF_ALL = (1 << (_DIFF_MAX - _DIFF_MIN + 1)) - 1
_DIFF_POS = sum(1 << (d - _DIFF_MIN) for d in range(1, _DIFF_MAX + 1))
_DIFF_NEG = sum(1 << (d - _DIFF_MIN) for d in range(_DIFF_MIN, 0))
_DIFF_ZERO = 1 << (0 - _DIFF_MIN)

_OU = re.compile(r"^(Over|Under) (\d+(?:\.\d+)?)$")
_QNR = re.compile(r"quarternr=(\d+)")


def _line_kind(x: float) -> str | None:
    twice = x * 2
    if abs(twice - round(twice)) > 1e-9:
        return None
    return "half" if round(twice) % 2 else "whole"


def _mask_for_pred(metric: str, win_fn, push_fn=None) -> tuple[int, int]:
    w = p = 0
    if metric == "diff":
        vals = range(_DIFF_MIN, _DIFF_MAX + 1)
    elif metric == "total":
        vals = range(0, _TOT_MAX + 1)
    elif metric in ("home", "away"):
        vals = range(0, _TEAM_MAX + 1)
    elif metric in ("parity", "home_parity", "away_parity"):
        vals = (0, 1)
    else:
        return 0, 0
    for i, v in enumerate(vals):
        if win_fn(v):
            w |= 1 << i
        elif push_fn is not None and push_fn(v):
            p |= 1 << i
    return w, p


def _generic(text: str, names: tuple[str, str]) -> str:
    home, away = names
    if home and (text.strip() == home or (len(home) > 2 and home in text)):
        text = text.replace(home, "\x00H")
    if away and (text.strip() == away or (len(away) > 2 and away in text)):
        text = text.replace(away, "\x00A")
    return text.replace("\x00H", "Home").replace("\x00A", "Away")


def _winner_2way(d: str):
    t = d.strip()
    if t in ("Home", "1"):
        return "diff", (lambda v: v > 0), None
    if t in ("Away", "2"):
        return "diff", (lambda v: v < 0), None
    return None


def _res_3way(d: str):
    t = d.strip()
    if t in ("Home", "1"):
        return "diff", (lambda v: v > 0), None
    if t in ("Draw", "X"):
        return "diff", (lambda v: v == 0), None
    if t in ("Away", "2"):
        return "diff", (lambda v: v < 0), None
    return None


def _dc(d: str):
    t = d.strip()
    if t in ("Home/Draw", "Home or Draw", "1X"):
        return "diff", (lambda v: v >= 0), None
    if t in ("Home/Away", "Home or Away", "12"):
        return "diff", (lambda v: v != 0), None
    if t in ("Draw/Away", "Draw or Away", "X2"):
        return "diff", (lambda v: v <= 0), None
    return None


def _dnb(d: str, refund_on: str = "Draw"):
    t = d.strip()
    r = _res_3way(t)
    if not r:
        return None
    ref_fn = {"Draw": (lambda v: v == 0), "Home": (lambda v: v > 0), "Away": (lambda v: v < 0)}[refund_on]
    if t == refund_on:
        return None
    return "diff", r[1], ref_fn


def _handicap(d: str):
    m = re.match(r"^(Home|Away|1|2)\s*\(?([+-]?\d+(?:\.\d+)?)\)?$", d.strip())
    if not m:
        return None
    side = "Home" if m.group(1) in ("Home", "1") else "Away"
    own = float(m.group(2))
    kind = _line_kind(own)
    if kind is None:
        return None
    if side == "Home":
        win = lambda v, o=own: v + o > 0
        push = (lambda v, o=own: v + o == 0) if kind == "whole" else None
    else:
        win = lambda v, o=own: -v + o > 0
        push = (lambda v, o=own: -v + o == 0) if kind == "whole" else None
    return "diff", win, push


def _ou(metric: str, d: str):
    t = d.strip()
    # Handle "Over 215.5" or "Home Over 108.5" after team replacement
    t = re.sub(r"^(Home|Away)\s+", "", t)
    m = _OU.match(t)
    if not m:
        return None
    x = float(m.group(2))
    kind = _line_kind(x)
    if kind is None:
        return None
    win = (lambda v, line=x: v > line) if m.group(1) == "Over" else (lambda v, line=x: v < line)
    push = (lambda v, line=x: v == line) if kind == "whole" else None
    return metric, win, push


def _oddeven(metric: str, d: str):
    t = d.strip()
    if t not in ("Odd", "Even"):
        return None
    want = 1 if t == "Odd" else 0
    return metric, (lambda v, w=want: (v % 2) == w), None


def _euro_hcp(d: str):
    m = re.match(r"^(Home|Draw|Away) \((\d+):(\d+)\)$", d.strip())
    if not m:
        return None
    side, hh, aa = m.group(1), int(m.group(2)), int(m.group(3))
    adj = hh - aa
    if side == "Home":
        return "diff", (lambda v, a=adj: v + a > 0), None
    if side == "Draw":
        return "diff", (lambda v, a=adj: v + a == 0), None
    return "diff", (lambda v, a=adj: v + a < 0), None


def _overtime_yn(d: str):
    t = d.strip()
    if t == "Yes":
        return "diff", (lambda v: v == 0), None
    if t == "No":
        return "diff", (lambda v: v != 0), None
    return None


def _over_exact_under(d: str):
    t = d.strip()
    m = re.match(r"^(Over|Under|Exact) (\d+(?:\.\d+)?)$", t)
    if not m:
        return None
    kind, line = m.group(1), float(m.group(2))
    if kind == "Over":
        return "total", (lambda v, l=line: v > l), None
    if kind == "Under":
        return "total", (lambda v, l=line: v < l), None
    return "total", (lambda v, l=line: v == l), None


def _winning_margin(d: str):
    t = d.strip()
    m = re.match(r"^(Home|Away) by (\d+)-(\d+)$", t)
    if m:
        side, lo, hi = m.group(1), int(m.group(2)), int(m.group(3))
        if side == "Home":
            return "diff", (lambda v, a=lo, b=hi: a <= v <= b), None
        return "diff", (lambda v, a=lo, b=hi: -b <= v <= -a), None
    m = re.match(r"^(Home|Away) by (\d+)\+$", t)
    if m:
        side, lo = m.group(1), int(m.group(2))
        if side == "Home":
            return "diff", (lambda v, a=lo: v >= a), None
        return "diff", (lambda v, a=lo: v <= -a), None
    return None


# Known Sportradar market IDs for Basketball (sr:sport:2)
# mid -> (family, label_prefix, scope, parser_fn)
_STATIC_MARKETS = {
    # Full game incl. overtime
    "219": ("lines", "Winner (incl. OT)", "ft_ot", _winner_2way),
    "223": ("lines", "Handicap (incl. OT)", "ft_ot", _handicap),
    "225": ("totals", "Total (incl. OT)", "ft_ot", lambda d: _ou("total", d)),
    "227": ("totals", "Home Total (incl. OT)", "ft_ot", lambda d: _ou("home", d)),
    "228": ("totals", "Away Total (incl. OT)", "ft_ot", lambda d: _ou("away", d)),
    "229": ("totals", "Odd/Even (incl. OT)", "ft_ot", lambda d: _oddeven("parity", d)),
    "290": ("lines", "Winning Margin (incl. OT)", "ft_ot", _winning_margin),

    # Regular time (excl. overtime)
    "1": ("lines", "1X2", "ft_reg", _res_3way),
    "10": ("lines", "Double Chance", "ft_reg", _dc),
    "11": ("lines", "Draw No Bet", "ft_reg", lambda d: _dnb(d, "Draw")),
    "12": ("lines", "Home No Bet", "ft_reg", lambda d: _dnb(d, "Home")),
    "13": ("lines", "Away No Bet", "ft_reg", lambda d: _dnb(d, "Away")),
    "14": ("lines", "Handicap", "ft_reg", _euro_hcp),
    "16": ("lines", "Asian Handicap", "ft_reg", _handicap),
    "18": ("totals", "Total", "ft_reg", lambda d: _ou("total", d)),
    "19": ("totals", "Home Total", "ft_reg", lambda d: _ou("home", d)),
    "20": ("totals", "Away Total", "ft_reg", lambda d: _ou("away", d)),
    "26": ("totals", "Odd/Even", "ft_reg", lambda d: _oddeven("parity", d)),
    "27": ("totals", "Home Odd/Even", "ft_reg", lambda d: _oddeven("home_parity", d)),
    "28": ("totals", "Away Odd/Even", "ft_reg", lambda d: _oddeven("away_parity", d)),
    "220": ("lines", "Overtime", "ft_reg", _overtime_yn),
    "297": ("totals", "Total (O/E/U)", "ft_reg", _over_exact_under),

    # 1st half / 2nd half
    "60": ("halves", "1H 1X2", "1h", _res_3way),
    "63": ("halves", "1H Double Chance", "1h", _dc),
    "64": ("halves", "1H Draw No Bet", "1h", lambda d: _dnb(d, "Draw")),
    "65": ("halves", "1H Handicap", "1h", _euro_hcp),
    "66": ("halves", "1H Asian Handicap", "1h", _handicap),
    "68": ("halves", "1H Total", "1h", lambda d: _ou("total", d)),
    "69": ("halves", "1H Home Total", "1h", lambda d: _ou("home", d)),
    "70": ("halves", "1H Away Total", "1h", lambda d: _ou("away", d)),
    "74": ("halves", "1H Odd/Even", "1h", lambda d: _oddeven("parity", d)),
    "83": ("halves", "2H 1X2", "2h", _res_3way),
    "85": ("halves", "2H Double Chance", "2h", _dc),
    "86": ("halves", "2H Draw No Bet", "2h", lambda d: _dnb(d, "Draw")),
    "87": ("halves", "2H Handicap", "2h", _euro_hcp),
    "88": ("halves", "2H Asian Handicap", "2h", _handicap),
    "90": ("halves", "2H Total", "2h", lambda d: _ou("total", d)),
    "91": ("halves", "2H Home Total", "2h", lambda d: _ou("home", d)),
    "92": ("halves", "2H Away Total", "2h", lambda d: _ou("away", d)),
    "94": ("halves", "2H Odd/Even", "2h", lambda d: _oddeven("parity", d)),
}


def _scope_from_desc(spec: str, desc: str) -> tuple[str, str, str]:
    """Infer (family_override_or_None, prefix_tag, scope) from specifier / market desc."""
    s = (spec or "").lower()
    d = (desc or "").lower()
    m_q = _QNR.search(s)
    if m_q:
        q = int(m_q.group(1))
        if 1 <= q <= 4:
            return "quarters", f"{q}Q ", f"q{q}"
    for q, words in ((1, ("1st quarter", "1st qtr", "q1", "quarter 1")),
                     (2, ("2nd quarter", "2nd qtr", "q2", "quarter 2")),
                     (3, ("3rd quarter", "3rd qtr", "q3", "quarter 3")),
                     (4, ("4th quarter", "4th qtr", "q4", "quarter 4"))):
        if any(w in d for w in words):
            return "quarters", f"{q}Q ", f"q{q}"
    if any(w in d for w in ("1st half", "first half", "1h ")):
        return "halves", "1H ", "1h"
    if any(w in d for w in ("2nd half", "second half", "2h ")):
        return "halves", "2H ", "2h"
    if "incl. overtime" in d or "incl. ot" in d or "including overtime" in d:
        return None, "", "ft_ot"
    return None, "", "ft_reg"


_POINTS_WORDS = re.compile(r"\b(1st|2nd|3rd|4th|first|second|third|fourth|half|quarter|qtr|q[1-4]|[12]h|home|away|teams?|total|over|under|"
                           r"points?|incl|including|excl|excluding|overtime|ot|regular|regulation|time|full|asian|handicap|spread|"
                           r"line|alternative|alternate|alt|odd|even|or|double|chance|draw|no|bet|1x2|winner|to|win|x)\b|[^a-z]")


def _on_the_score(gen_market: str) -> bool:
    """True when a market's name holds only words about the score of the game, a half or a quarter. A player's name, "3 pts
    made", "free throws", "consecutive" or "lowest scoring" means it counts something else, and must not pass for points."""
    return not _POINTS_WORDS.sub("", gen_market).strip()


def _infer_market(mid: str, spec: str, market_desc: str, o_desc: str, names: tuple[str, str]):
    """Fallback description-based classifier for SportyBet basketball markets (quarters, halves, alt lines)."""
    gen_market = _generic(market_desc or "", names).lower()
    gen_out = _generic(o_desc or "", names)
    fam_ov, tag, scope = _scope_from_desc(spec, gen_market)
    ot_tag = " (incl. OT)" if scope == "ft_ot" else ""

    # Skip player props, race-to, winning margin, combos for now (those stay in Other markets)
    if any(k in gen_market for k in ("player", "race to", "winning margin", "double-double", "triple-double",
                                      "rebound", "assist", "3-pointer", "three pointer", "block", "steal",
                                      "highest scoring", " & ", "both teams")) or not _on_the_score(gen_market):
        return None

    if "odd/even" in gen_market or "odd or even" in gen_market:
        if "home" in gen_market:
            res = _oddeven("home_parity", gen_out)
            fam = fam_ov or "totals"
            return (fam, f"{tag}Home Odd/Even{ot_tag}", scope, *res) if res else None
        if "away" in gen_market:
            res = _oddeven("away_parity", gen_out)
            fam = fam_ov or "totals"
            return (fam, f"{tag}Away Odd/Even{ot_tag}", scope, *res) if res else None
        res = _oddeven("parity", gen_out)
        fam = fam_ov or "totals"
        return (fam, f"{tag}Odd/Even{ot_tag}", scope, *res) if res else None

    if "handicap" in gen_market or "spread" in gen_market:
        res = _handicap(gen_out) or _euro_hcp(gen_out)
        if res:
            fam = fam_ov or "lines"
            return fam, f"{tag}Handicap{ot_tag}", scope, *res
        return None

    if "total" in gen_market or "over/under" in gen_market:
        if "home" in gen_market:
            res = _ou("home", gen_out)
            fam = fam_ov or "totals"
            return (fam, f"{tag}Home Total{ot_tag}", scope, *res) if res else None
        if "away" in gen_market:
            res = _ou("away", gen_out)
            fam = fam_ov or "totals"
            return (fam, f"{tag}Away Total{ot_tag}", scope, *res) if res else None
        res = _ou("total", gen_out)
        fam = fam_ov or "totals"
        return (fam, f"{tag}Total{ot_tag}", scope, *res) if res else None

    if "double chance" in gen_market:
        res = _dc(gen_out)
        fam = fam_ov or "lines"
        return (fam, f"{tag}Double Chance", scope, *res) if res else None

    if "draw no bet" in gen_market:
        res = _dnb(gen_out, "Draw")
        fam = fam_ov or "lines"
        return (fam, f"{tag}Draw No Bet", scope, *res) if res else None

    if "1x2" in gen_market:
        res = _res_3way(gen_out)
        fam = fam_ov or "lines"
        return (fam, f"{tag}1X2", scope, *res) if res else None

    if "winner" in gen_market:
        res = _winner_2way(gen_out)
        fam = fam_ov or "lines"
        return (fam, f"{tag}Winner{ot_tag}", scope, *res) if res else None

    return None


# Quarter market IDs whose period comes from `quarternr=N` in specifier
_QUARTER_MARKETS = {
    "235": ("1X2", _res_3way),
    "236": ("Total", lambda d: _ou("total", d)),
    "302": ("Draw No Bet", lambda d: _dnb(d, "Draw")),
    "303": ("Handicap", _handicap),
    "304": ("Odd/Even", lambda d: _oddeven("parity", d)),
}


@lru_cache(maxsize=200_000)
def _masks_cached(mid: str, spec: str, market_desc_gen: str, o_desc_gen: str):
    q_entry = _QUARTER_MARKETS.get(str(mid))
    if q_entry is not None:
        m_q = _QNR.search((spec or "").lower())
        if m_q and 1 <= int(m_q.group(1)) <= 4:
            q = int(m_q.group(1))
            q_label, fn = q_entry
            parsed = fn(o_desc_gen)
            if not parsed:
                return None
            family, prefix, scope = "quarters", f"{q}Q {q_label}", f"q{q}"
            metric, win_fn, push_fn = parsed
            win_mask, push_mask = _mask_for_pred(metric, win_fn, push_fn)
            return (family, prefix, scope, metric, win_mask, push_mask) if win_mask else None

    entry = _STATIC_MARKETS.get(str(mid))
    if entry is not None:
        family, prefix, scope, fn = entry
        parsed = fn(o_desc_gen)
        if not parsed:
            return None
        metric, win_fn, push_fn = parsed
    else:
        inferred = _infer_market(str(mid), spec, market_desc_gen, o_desc_gen, ("", ""))
        if not inferred:
            return None
        family, prefix, scope, metric, win_fn, push_fn = inferred

    win_mask, push_mask = _mask_for_pred(metric, win_fn, push_fn)
    if not win_mask:
        return None
    return family, prefix, scope, metric, win_mask, push_mask


def _masks(mid: str, spec: str, market_desc: str, o_desc: str, home: str = "", away: str = ""):
    names = (home, away)
    return _masks_cached(str(mid), spec or "", _generic(market_desc or "", names), _generic(o_desc or "", names))


def classify_outcome(mid: str, spec: str, o_desc: str, names: tuple[str, str] = ("", ""), market_desc: str = ""):
    """Classify a single basketball selection -> (family, prefix, scope, metric, win_mask, push_mask) or None."""
    return _masks(str(mid), spec or "", market_desc or "", o_desc or "", names[0] or "", names[1] or "")


def build_priced(event: dict, family: str = "lines") -> dict:
    """Build {label: pick_dict} for all active outcomes in `family` for a basketball event."""
    names = (event.get("homeTeamName") or "", event.get("awayTeamName") or "")
    out = {}
    for m in event.get("markets") or []:
        mid, spec, desc = str(m.get("id", "")), m.get("specifier") or "", m.get("desc", "")
        for o in m.get("outcomes") or []:
            r = _masks(mid, spec, desc, o.get("desc", ""), *names)
            if not r or r[0] != family:
                continue
            try:
                odds, prob = float(o["odds"]), float(o["probability"])
            except (KeyError, ValueError, TypeError):
                continue
            if o.get("isActive") != 1 or odds <= 1:
                continue
            fam, prefix, scope, metric, win_m, push_m = r
            out[f"{prefix}: {o['desc']}"] = {
                "win": win_m,
                "push": push_m,
                "scope": scope,
                "metric": metric,
                "sport": "basketball",
                "odds": odds,
                "prob": prob,
                "ret": odds * prob,
                "market": desc,
                "mid": mid,
                "spec": spec,
                "oid": o.get("id"),
                "family": fam,
                "desc": o.get("desc", ""),
            }
    _resolve_refunds(out)
    return out


def _resolve_refunds(priced: dict):
    """Resolve push probabilities for whole-point spreads, whole-number totals, and Draw No Bet."""
    plain = {}
    for k, v in priced.items():
        if not v["push"]:
            key = (v["scope"], v["metric"], v["win"])
            if key not in plain:
                plain[key] = (k, v["prob"])
    for v in priced.values():
        if not v["push"]:
            continue
        key = (v["scope"], v["metric"], v["push"])
        hit = plain.get(key)
        if not hit and v["metric"] in ("total", "home", "away", "diff"):
            # e.g. push on exact integer L is P(>= L) - P(> L) = P(Over L-0.5) - P(Over L+0.5)
            for (sc, met, wa), (ka, pa) in plain.items():
                if sc == v["scope"] and met == v["metric"] and (wa & v["push"] == v["push"]):
                    wb = wa ^ v["push"]
                    if (sc, met, wb) in plain:
                        _, pb = plain[(sc, met, wb)]
                        if pa - pb > 0:
                            hit = (f"{ka.split(': ', 1)[0]}: exact line", pa - pb)
                            break
        v["prob_cond"] = v["prob"]
        if hit:
            label, p_push = hit
            p_push = max(0.0, min(0.99, p_push))
            v.update(
                prob=v["prob_cond"] * (1 - p_push),
                push_prob=p_push,
                refund_on=label,
                ret=v["odds"] * v["prob_cond"] * (1 - p_push) + p_push,
            )
        else:
            v.update(cond=True, push_prob=None, refund_on=None)


def priced_all(event: dict, families=MAIN_FAMILIES) -> dict:
    out = {}
    for f in families:
        out.update(build_priced(event, f))
    return out


def families_present(event: dict) -> dict[str, bool]:
    """Which basketball families have at least one active or listed market in this event."""
    names = (event.get("homeTeamName") or "", event.get("awayTeamName") or "")
    present = {f: False for f in FAMILIES}
    for m in event.get("markets") or []:
        mid, spec, desc = str(m.get("id", "")), m.get("specifier") or "", m.get("desc", "")
        for o in m.get("outcomes") or []:
            r = _masks(mid, spec, desc, o.get("desc", ""), *names)
            if r:
                present[r[0]] = True
                break
        if all(present.values()):
            break
    return present


def other_markets(event: dict) -> list[dict]:
    """Unmodelled basketball markets (Player Points/Rebounds/Assists, Race To, Winning Margin, etc.)."""
    names = (event.get("homeTeamName") or "", event.get("awayTeamName") or "")
    out = []
    for m in event.get("markets") or []:
        mid, spec, desc = str(m.get("id", "")), m.get("specifier") or "", m.get("desc", "")
        outs = m.get("outcomes") or []
        if any(_masks(mid, spec, desc, o.get("desc", ""), *names) for o in outs):
            continue
        rows = []
        for o in outs:
            try:
                odds, prob = float(o["odds"]), float(o["probability"])
            except (KeyError, ValueError, TypeError):
                continue
            if o.get("isActive") == 1 and odds > 1:
                rows.append({"desc": o.get("desc", ""), "odds": odds, "prob": prob, "ret": odds * prob})
        if rows:
            out.append({"market": desc, "group": _group(desc), "outcomes": rows})
    return out


def _group(desc: str) -> str:
    d = (desc or "").lower()
    if any(k in d for k in ("player", "points", "rebound", "assist", "3-point", "three", "double-double", "block", "steal")):
        return "Players"
    if any(k in d for k in ("quarter", "1st half", "2nd half", "half", "q1", "q2", "q3", "q4")):
        return "Quarters & Halves"
    if any(k in d for k in ("race to", "first", "last", "margin", "overtime", "highest")):
        return "Margin & Milestones"
    return "Other"


def covers(a: dict, b: dict) -> bool:
    """True when basketball pick `a` does at least as well as `b` in every possible outcome."""
    sa, ma = a.get("scope"), a.get("metric")
    sb, mb = b.get("scope"), b.get("metric")
    if sa == sb and ma == mb:
        aw, bw = a["win"], b["win"] | b.get("maybe", 0)
        return (bw & ~aw) == 0 and ((bw | b["push"]) & ~(aw | a["push"])) == 0

    # Cross-scope: Regulation Time (ft_reg) vs Including Overtime (ft_ot)
    # Because overtime occurs ONLY when diff_reg == 0:
    # - diff_reg != 0 => diff_ot == diff_reg
    # - total_ot >= total_reg always
    if ma == mb == "diff" and {sa, sb} == {"ft_ot", "ft_reg"}:
        if sa == "ft_ot" and sb == "ft_reg":
            # Any non-zero regulation result implies the same margin in OT; draw in reg cannot guarantee a win in OT.
            bw_tot = b["win"] | b["push"] | b.get("maybe", 0)
            if bw_tot & _DIFF_ZERO:
                return False
            aw, bw = a["win"], b["win"] | b.get("maybe", 0)
            return (bw & ~aw) == 0 and ((bw | b["push"]) & ~(aw | a["push"])) == 0
        if sa == "ft_reg" and sb == "ft_ot":
            # Regulation win can't guarantee an OT cover if regulation tied (diff_reg == 0 -> diff_ot could be anything)
            return False

    if ma == mb == "total" and {sa, sb} == {"ft_ot", "ft_reg"}:
        # Over X (incl. OT) covers Over X (reg); Under X (reg) covers Under X (incl. OT)
        if sa == "ft_ot" and sb == "ft_reg":
            # Over X (incl. OT) covers Over X (reg) when `a` is upward-closed (Over) and covers all winning/pushing bits of `b`.
            aw, bw = a["win"], b["win"] | b["push"]
            is_over = (a["win"] >> _TOT_MAX) == 1 and a["push"] == 0 and (a["win"] & 1) == 0
            if is_over and (bw & ~aw) == 0:
                return True
        if sa == "ft_reg" and sb == "ft_ot":
            is_under = (b["win"] & 1) == 1 and b["push"] == 0
            if is_under and (b["win"] & ~a["win"]) == 0:
                return True
    return False


def relation(a: dict | None, b: dict | None) -> str:
    """How two basketball picks on the SAME game relate."""
    if a is None or b is None:
        return "unrelated"
    sa, ma = a.get("scope"), a.get("metric")
    sb, mb = b.get("scope"), b.get("metric")
    if sa == sb and ma == mb:
        if a["win"] == b["win"] and a["push"] == b["push"] and a.get("maybe", 0) == b.get("maybe", 0):
            return "same"
        if covers(b, a):
            return "b_covers_a"
        if covers(a, b):
            return "a_covers_b"
        reach = lambda x: x["win"] | x["push"] | x.get("maybe", 0)
        return "conflict" if not (reach(a) & reach(b)) else "overlap"

    if ma == mb == "diff" and {sa, sb} == {"ft_ot", "ft_reg"}:
        if covers(b, a):
            return "b_covers_a"
        if covers(a, b):
            return "a_covers_b"
        # Check if non-zero parts conflict (e.g. ft_reg Home vs ft_ot Away)
        ra = (a["win"] | a["push"]) & ~_DIFF_ZERO
        rb = (b["win"] | b["push"]) & ~_DIFF_ZERO
        a_has_draw = bool((a["win"] | a["push"]) & _DIFF_ZERO)
        b_has_draw = bool((b["win"] | b["push"]) & _DIFF_ZERO)
        if not a_has_draw and not b_has_draw and not (ra & rb):
            return "conflict"
        return "overlap"

    if ma == mb == "total" and {sa, sb} == {"ft_ot", "ft_reg"}:
        if covers(b, a):
            return "b_covers_a"
        if covers(a, b):
            return "a_covers_b"
        return "overlap"

    return "unrelated"


def alternatives(priced: dict, label: str | None = None, base: dict | None = None):
    """Safer and riskier alternatives for a basketball pick in the same game."""
    base = base if base is not None else priced[label]
    key = lambda v: (v.get("scope"), v.get("metric"), v["win"], v["push"])
    safer, riskier = {}, {}
    for k, v in priced.items():
        if k == label or key(v) == key(base):
            continue
        if covers(v, base):
            cur = safer.get(key(v))
            if cur is None or v["odds"] > cur[1]["odds"]:
                safer[key(v)] = (k, v)
        elif covers(base, v) and v["win"]:
            cur = riskier.get(key(v))
            if cur is None or v["odds"] < cur[1]["odds"]:
                riskier[key(v)] = (k, v)
    s = sorted(safer.values(), key=lambda kv: kv[1]["prob"])
    r = sorted(riskier.values(), key=lambda kv: -kv[1]["prob"])
    return s, r


def headline(event: dict | None, priced: dict | None = None) -> dict:
    """Main prices for a basketball game list: Winner 1/2, main Handicap, main Total O/U."""
    p_lines = priced if priced is not None else build_priced(event, "lines")
    p_tot = priced if priced is not None else build_priced(event, "totals")

    def _pick_odds(p_map, prefix):
        hits = [(k, v) for k, v in p_map.items() if k.startswith(prefix)]
        if not hits:
            return None
        # Prefer the line closest to 50% probability (balanced main line)
        k, best = min(hits, key=lambda kv: abs((kv[1].get("prob") or 0.5) - 0.5))
        desc = best.get("desc") or best.get("odesc") or k.split(": ", 1)[-1]
        return {**best, "_desc": desc}

    h_ml = p_lines.get("Winner (incl. OT): Home") or p_lines.get("1X2: Home")
    a_ml = p_lines.get("Winner (incl. OT): Away") or p_lines.get("1X2: Away")
    spread_h = _pick_odds(p_lines, "Handicap (incl. OT): Home")
    tot_over = _pick_odds(p_tot, "Total (incl. OT): Over")
    tot_under = None
    if tot_over:
        line_str = tot_over["_desc"].replace("Over ", "")
        tot_under = p_tot.get(f"Total (incl. OT): Under {line_str}")

    return {
        "h": h_ml["odds"] if h_ml else None,
        "a": a_ml["odds"] if a_ml else None,
        "spread": f'{spread_h["_desc"]} @ {spread_h["odds"]}' if spread_h else None,
        "total_line": tot_over["_desc"].replace("Over ", "") if tot_over else None,
        "over": tot_over["odds"] if tot_over else None,
        "under": tot_under["odds"] if tot_under else None,
    }


def leg_info(mid: str, spec: str, outcome_desc: str, names: tuple[str, str] = ("", ""), market_desc: str = "") -> dict | None:
    """Turn one basketball booking-code leg into its comparison dict, or None if unmodelled."""
    r = _masks(str(mid), spec or "", market_desc or "", outcome_desc, names[0] or "", names[1] or "")
    if not r:
        return None
    return {
        "family": r[0],
        "label": f"{r[1]}: {outcome_desc}",
        "scope": r[2],
        "metric": r[3],
        "win": r[4],
        "push": r[5],
        "sport": "basketball",
    }


def settle_from_score(mid: str, spec: str, outcome_desc: str, names: tuple[str, str], result: tuple[int, int, int, int],
                      market_desc: str = "", periods: dict | None = None) -> str:
    """Settle a basketball leg from (h1, a1, h2, a2) and optional period-level `periods`.
    Supports `ft_ot`, `1h`, `2h`, and (when `periods` is present) `ft_reg` & `q1`..`q4`.
    Returns 'won', 'lost', 'void', or 'manual'."""
    info = leg_info(mid, spec, outcome_desc, names, market_desc)
    if not info:
        return "manual"
    scope, metric = info["scope"], info["metric"]
    h1, a1, h2, a2 = result
    if scope == "ft_ot":
        h, a = h1 + h2, a1 + a2
    elif scope == "1h":
        h, a = h1, a1
    elif scope == "2h":
        h, a = h2, a2
    elif scope == "ft_reg":
        if periods and periods.get("reg"):
            h, a = periods["reg"]
        elif str(mid) == "220" and h1 + h2 != a1 + a2 and h1 + h2 > 0:
            # No draw possible unless teams tied in regulation; cannot prove OT did not happen without period_scores
            return "manual"
        else:
            return "manual"
    elif scope in ("q1", "q2", "q3", "q4"):
        qi = int(scope[1]) - 1
        qs = (periods or {}).get("quarters") or []
        if qi < len(qs):
            h, a = int(qs[qi][0]), int(qs[qi][1])
        else:
            return "manual"
    else:
        return "manual"

    if metric == "diff":
        val = h - a
        idx = val - _DIFF_MIN
        if not (0 <= idx <= _DIFF_MAX - _DIFF_MIN):
            return "manual"
    elif metric == "total":
        val = h + a
        idx = val
        if not (0 <= idx <= _TOT_MAX):
            return "manual"
    elif metric == "home":
        idx = h
        if not (0 <= idx <= _TEAM_MAX):
            return "manual"
    elif metric == "away":
        idx = a
        if not (0 <= idx <= _TEAM_MAX):
            return "manual"
    elif metric == "parity":
        idx = (h + a) % 2
    elif metric == "home_parity":
        idx = h % 2
    elif metric == "away_parity":
        idx = a % 2
    else:
        return "manual"

    bit = 1 << idx
    if info["win"] & bit:
        return "won"
    if info["push"] & bit:
        return "void"
    return "lost"
