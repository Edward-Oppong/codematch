"""Implied Poisson Goal Model — derives team expected goals (xG) from SportyBet's own 1X2 and O/U 2.5 odds.

No external team stats or APIs required: SportyBet's main lines (1X2 + Over/Under 2.5) uniquely
determine a pair of Poisson scoring rates (lambda_home, lambda_away) via coarse-to-fine search.
Those rates then price all other goal, BTTS, and double-chance lines for comparison against
SportyBet's posted probabilities.
"""
import math
import re
from functools import lru_cache

from . import devig

MAX_GOALS = 12
_FACTORIALS = [math.factorial(k) for k in range(MAX_GOALS + 1)]
DC_RHO = -0.11  # Dixon-Coles low-score correlation (raises 0-0 / 1-1 draw mass, trims 1-0 / 0-1)


def _poisson_pmf(lam: float) -> list[float]:
    e = math.exp(-lam)
    return [e * (lam ** k) / _FACTORIALS[k] for k in range(MAX_GOALS + 1)]


@lru_cache(maxsize=512)
def _score_matrix(lh: float, la: float, rho: float = DC_RHO) -> tuple[tuple[float, ...], ...]:
    """Normalized (MAX_GOALS+1)x(MAX_GOALS+1) score probability matrix with Dixon-Coles correction."""
    ph = _poisson_pmf(lh)
    pa = _poisson_pmf(la)
    mat = [[ph[i] * pa[j] for j in range(MAX_GOALS + 1)] for i in range(MAX_GOALS + 1)]
    if rho:
        mat[0][0] *= max(0.0, 1.0 - lh * la * rho)
        mat[1][0] *= max(0.0, 1.0 + la * rho)
        mat[0][1] *= max(0.0, 1.0 + lh * rho)
        mat[1][1] *= max(0.0, 1.0 - rho)
    tot = sum(sum(row) for row in mat)
    if tot > 0:
        inv = 1.0 / tot
        return tuple(tuple(mat[i][j] * inv for j in range(MAX_GOALS + 1)) for i in range(MAX_GOALS + 1))
    return tuple(tuple(row) for row in mat)


def _match_probs(lh: float, la: float, mat: list[list[float]] | None = None) -> tuple[float, float, float, float]:
    """Return (p_home, p_draw, p_away, p_over25) from the Dixon-Coles corrected score matrix."""
    mat = mat if mat is not None else _score_matrix(lh, la)
    p_h = p_d = p_a = p_o25 = 0.0
    for i in range(MAX_GOALS + 1):
        row = mat[i]
        for j in range(MAX_GOALS + 1):
            p = row[j]
            if i > j:
                p_h += p
            elif i == j:
                p_d += p
            else:
                p_a += p
            if i + j > 2:
                p_o25 += p
    return p_h, p_d, p_a, p_o25


def _extract_anchor_probs(picks_list: list[dict]) -> tuple[float, float, float, float] | None:
    """Extract implied (p_home, p_draw, p_away, p_over25) from a match's picks list.
    Prefers de-vigged odds (1/odds normalized) when available so SportyBet's prob padding
    on O/U 2.5 doesn't bias the fitted (lh, la)."""
    p_h = p_d = p_a = p_o25 = p_u25 = None
    o_h = o_d = o_a = o_o25 = o_u25 = None
    for p in picks_list:
        lbl = (p.get("label") or "").strip()
        prob = p.get("prob")
        odds = p.get("odds")
        if (prob is None or prob <= 0) and (odds is None or odds <= 1.0):
            continue
        low = lbl.lower()
        if low in ("1x2: home", "1x2: 1", "1x2 - home", "match result: home"):
            p_h, o_h = prob, odds
        elif low in ("1x2: draw", "1x2: x", "1x2 - draw", "match result: draw"):
            p_d, o_d = prob, odds
        elif low in ("1x2: away", "1x2: 2", "1x2 - away", "match result: away"):
            p_a, o_a = prob, odds
        elif "over 2.5" in low and ("total" in low or "o/u" in low or low.startswith("over 2.5") or ": over 2.5" in low):
            if not any(x in low for x in ("1st", "2nd", "1h ", "2h ", "corner", "card", "booking", "home total", "away total", " & ", "combo", "ht/ft", "early", "minute")):
                p_o25, o_o25 = prob, odds
        elif "under 2.5" in low and ("total" in low or "o/u" in low or low.startswith("under 2.5") or ": under 2.5" in low):
            if not any(x in low for x in ("1st", "2nd", "1h ", "2h ", "corner", "card", "booking", "home total", "away total", " & ", "combo", "ht/ft", "early", "minute")):
                p_u25, o_u25 = prob, odds

    if o_h and o_h > 1.0 and o_d and o_d > 1.0 and o_a and o_a > 1.0:
        th, td, ta = devig.shin((o_h, o_d, o_a))
    elif p_h and p_d and p_a and (p_h + p_d + p_a) > 0:
        s = p_h + p_d + p_a
        th, td, ta = p_h / s, p_d / s, p_a / s
    else:
        return None

    if o_o25 and o_o25 > 1.0 and o_u25 and o_u25 > 1.0:
        to25 = devig.normalize((o_o25, o_u25), method="smart")[0]
    elif p_o25 is not None:
        to25 = p_o25
    elif p_u25 is not None:
        to25 = 1.0 - p_u25
    else:
        return None

    return th, td, ta, min(max(to25, 0.05), 0.95)


_NOT_FULL_TIME_TOTAL = ("1st", "2nd", "1h ", "2h ", "corner", "card", "booking", "home total", "away total", " & ",
                        "combo", "ht/ft", "early", "minute", "/")


def _extract_extra_total_anchors(picks_list: list[dict]) -> dict[float, float]:
    """Extract de-vigged Over 3.5 / 4.5 probabilities to pin blowout tails on lopsided matches."""
    pairs: dict[float, dict[str, tuple[float | None, float | None]]] = {}
    for p in picks_list:
        lbl = (p.get("label") or "").lower().strip()
        if any(x in lbl for x in _NOT_FULL_TIME_TOTAL):
            continue
        for line in (3.5, 4.5):
            # only the full-game total itself ("Total: Over 3.5"), never a combo or a window of the game
            if lbl in (f"total: over {line}", f"over {line}", f"o/u: over {line}"):
                pairs.setdefault(line, {})["over"] = (p.get("odds"), p.get("prob"))
            elif lbl in (f"total: under {line}", f"under {line}", f"o/u: under {line}"):
                pairs.setdefault(line, {})["under"] = (p.get("odds"), p.get("prob"))
    out: dict[float, float] = {}
    for line, side in pairs.items():
        if "over" in side and "under" in side:
            oo, po = side["over"]
            ou, pu = side["under"]
            if oo and oo > 1.0 and ou and ou > 1.0:
                po_fair = devig.normalize((oo, ou), method="smart")[0]
                out[line] = min(max(po_fair, 0.02), 0.98)
            elif po is not None and pu is not None and (po + pu) > 0:
                out[line] = min(max(po / (po + pu), 0.02), 0.98)
    return out


def fit_event(picks_list: list[dict]) -> dict | None:
    """Fit implied (lh, la) Poisson rates from a match's 1X2 + Over/Under 2.5 (and 3.5/4.5) picks."""
    anchors = _extract_anchor_probs(picks_list)
    if anchors is None:
        return None
    th, td, ta, to25 = anchors
    extra_totals = _extract_extra_total_anchors(picks_list)
    to35 = extra_totals.get(3.5)
    to45 = extra_totals.get(4.5)

    def loss(lh: float, la: float) -> float:
        mat = _score_matrix(lh, la)
        ph, pd, pa, po25 = _match_probs(lh, la, mat=mat)
        err = (ph - th) ** 2 + (pd - td) ** 2 + (pa - ta) ** 2 + 1.5 * (po25 - to25) ** 2
        if to35 is not None:
            po35 = sum(mat[i][j] for i in range(MAX_GOALS + 1) for j in range(MAX_GOALS + 1) if i + j > 3)
            err += 0.9 * (po35 - to35) ** 2
        if to45 is not None:
            po45 = sum(mat[i][j] for i in range(MAX_GOALS + 1) for j in range(MAX_GOALS + 1) if i + j > 4)
            err += 0.7 * (po45 - to45) ** 2
        return err

    # Coarse grid search (covers heavy mismatches up to 5.2 expected goals)
    best_lh, best_la, best_err = 1.3, 1.1, 1e9
    for ih in range(2, 54, 4):
        lh = ih / 10.0
        for ia in range(2, 54, 4):
            la = ia / 10.0
            err = loss(lh, la)
            if err < best_err:
                best_lh, best_la, best_err = lh, la, err

    # Coordinate refinement
    for step in (0.15, 0.04, 0.01):
        improved = True
        while improved:
            improved = False
            for dlh, dla in ((step, 0), (-step, 0), (0, step), (0, -step)):
                nh = min(max(best_lh + dlh, 0.15), 5.5)
                na = min(max(best_la + dla, 0.15), 5.5)
                err = loss(nh, na)
                if err < best_err - 1e-9:
                    best_lh, best_la, best_err = nh, na, err
                    improved = True

    return {
        "lh": round(best_lh, 3),
        "la": round(best_la, 3),
        "total_xg": round(best_lh + best_la, 2),
        "fit_err": round(best_err, 5),
    }


# ── regex patterns used by model_prob ──────────────────────────────────────
_TOTAL_RE = re.compile(r"\b(over|under)\s+(\d+(?:\.\d+)?)\b", re.I)
# Asian Handicap: "Home (-1.5)", "Away +0.5", "Home (0)" etc.
_AH_RE = re.compile(r"^(home|away)\s*[\(]?\s*([+-]?\d+\.?\d*)\s*[\)]?$", re.I)
# European Handicap: "Home (0:1)", "Draw (1:0)" etc.
_EH_RE = re.compile(r"(home|draw|away)\s*\(\s*(\d+)\s*:\s*(\d+)\s*\)", re.I)

# Markets / keywords to skip entirely — non-goal stats or cross-half HT/FT combos
_SKIP = (
    "/ft", "ht/", "corner", "booking", "card", "shot",
    "foul", "offside", "player", "goalkeeper", "throw-in", "post",
)

# Typical share of full-time goals scored in 1st half vs 2nd half
_HALF_SHARE = {"1h": (0.45, -0.06), "2h": (0.55, -0.06)}


# ── small Poisson helpers ───────────────────────────────────────────────────

def _team_ou_prob(mat: list[list[float]], is_home: bool, is_over: bool, line: float) -> float:
    """P(team scores strictly over/under <line>) from the joint score matrix."""
    p = 0.0
    for i in range(MAX_GOALS + 1):
        row = mat[i]
        for j in range(MAX_GOALS + 1):
            k = i if is_home else j
            if (k > line) if is_over else (k < line):
                p += row[j]
    return p


def _asian_hcap_probs(mat: list[list[float]], side: str, hval: float):
    """(p_win_outright, p_push) for an Asian handicap from the score matrix."""
    p_win = p_push = 0.0
    for i in range(MAX_GOALS + 1):
        row = mat[i]
        for j in range(MAX_GOALS + 1):
            diff = (i - j) if side == "home" else (j - i)
            adj = diff + hval
            if adj > 1e-9:
                p_win += row[j]
            elif abs(adj) < 1e-9:
                p_push += row[j]
    return p_win, p_push


def _euro_hcap_prob(mat: list[list[float]], side: str, hh: int, aa: int) -> float:
    """P(side wins) in a European handicap (hh / aa goals added to each team's score)."""
    p = 0.0
    for i in range(MAX_GOALS + 1):
        row = mat[i]
        for j in range(MAX_GOALS + 1):
            adj_h, adj_a = i + hh, j + aa
            if (side == "home" and adj_h > adj_a) or \
               (side == "draw" and adj_h == adj_a) or \
               (side == "away" and adj_a > adj_h):
                p += row[j]
    return p


def _combo_part_pred(part: str):
    """Return a predicate(i, j) for one sub-part of a combo outcome, or None."""
    p = part.strip().lower()
    if p in ("home", "1"):
        return lambda i, j: i > j
    if p in ("draw", "x"):
        return lambda i, j: i == j
    if p in ("away", "2"):
        return lambda i, j: i < j
    if p in ("home/draw", "home or draw", "1x"):
        return lambda i, j: i >= j
    if p in ("draw/away", "draw or away", "x2"):
        return lambda i, j: i <= j
    if p in ("home/away", "home or away", "12"):
        return lambda i, j: i != j
    if p in ("yes", "gg", "btts yes"):
        return lambda i, j: i > 0 and j > 0
    if p in ("no", "ng", "btts no"):
        return lambda i, j: i == 0 or j == 0
    m = _TOTAL_RE.search(p)
    if m:
        is_over = m.group(1).lower() == "over"
        line = float(m.group(2))
        return (lambda i, j: i + j > line) if is_over else (lambda i, j: i + j < line)
    return None


# ── main model_prob ─────────────────────────────────────────────────────────

def model_prob(fit: dict | None, label: str) -> float | None:
    """Compute the Dixon-Coles Poisson model probability for any supported goal-market pick label.

    Covers: 1X2, Double Chance, Draw/Home/Away No Bet, BTTS,
            Total Goals Over/Under (all lines),
            Home Total / Away Total Over/Under (all lines),
            Asian Handicap (all lines), European Handicap,
            Combo markets (1X2 & Total, 1X2 & BTTS, Double Chance & Total/BTTS),
            and 1H / 2H equivalents.

    Returns None for markets the model doesn't cover (corners, bookings, stats, etc.),
    so callers can fall back to the bookmaker's stated probability unchanged.
    """
    if not fit or not label:
        return None
    low = label.lower().strip()
    if any(x in low for x in _SKIP):
        return None

    # Split "Market Prefix: Outcome" so each branch gets clean strings.
    if ": " in label:
        raw_prefix, outcome = label.split(": ", 1)
        prefix = raw_prefix.lower().strip()
        out = outcome.lower().strip()
    else:
        prefix, out = low, ""

    # Detect 1H / 2H prefix and scale expected goals accordingly
    lh, la = fit["lh"], fit["la"]
    rho = DC_RHO
    for tag, (share, h_rho) in _HALF_SHARE.items():
        if prefix.startswith(tag + " "):
            prefix = prefix[len(tag) + 1:].strip()
            if tag == "1h" and fit.get("half_1h"):
                lh, la = fit["half_1h"]
                rho = h_rho
            else:
                lh, la, rho = lh * share, la * share, h_rho
            break

    mat = _score_matrix(lh, la, rho=rho)
    p_h, p_d, p_a, _ = _match_probs(lh, la, mat=mat)

    # ── 1X2 ────────────────────────────────────────────────────────────────
    if prefix == "1x2":
        return {"home": p_h, "1": p_h, "draw": p_d, "x": p_d, "away": p_a, "2": p_a}.get(out)

    # ── Double Chance ───────────────────────────────────────────────────────
    if prefix == "double chance":
        if out in ("home/draw", "home or draw", "1x"):
            return p_h + p_d
        if out in ("draw/away", "draw or away", "x2"):
            return p_d + p_a
        if out in ("home/away", "home or away", "12"):
            return p_h + p_a
        return None

    # ── Draw / Home / Away No Bet ───────────────────────────────────────────
    if prefix == "draw no bet":
        return {"home": p_h, "away": p_a}.get(out)
    if prefix == "home no bet":
        return {"draw": p_d, "away": p_a}.get(out)
    if prefix == "away no bet":
        return {"home": p_h, "draw": p_d}.get(out)

    # ── BTTS ────────────────────────────────────────────────────────────────
    if prefix in ("btts", "both teams to score"):
        p_gg = sum(mat[i][j] for i in range(1, MAX_GOALS + 1) for j in range(1, MAX_GOALS + 1))
        return {"yes": p_gg, "gg": p_gg, "no": 1.0 - p_gg, "ng": 1.0 - p_gg}.get(out)

    # ── Total Goals — any line ──────────────────────────────────────────────
    if prefix == "total":
        m = _TOTAL_RE.search(out)
        if m:
            is_over = m.group(1).lower() == "over"
            line = float(m.group(2))
            return sum(mat[i][j]
                       for i in range(MAX_GOALS + 1) for j in range(MAX_GOALS + 1)
                       if (i + j > line if is_over else i + j < line))
        return None

    # ── Home Total / Away Total — team goals, any line ──────────────────────
    if prefix == "home total":
        m = _TOTAL_RE.search(out)
        return _team_ou_prob(mat, True, m.group(1).lower() == "over", float(m.group(2))) if m else None
    if prefix == "away total":
        m = _TOTAL_RE.search(out)
        return _team_ou_prob(mat, False, m.group(1).lower() == "over", float(m.group(2))) if m else None

    # ── Asian Handicap — any line ───────────────────────────────────────────
    if prefix == "asian handicap":
        m = _AH_RE.match(out)
        if not m:
            return None
        p_win, _ = _asian_hcap_probs(mat, m.group(1).lower(), float(m.group(2)))
        return p_win

    # ── European Handicap ───────────────────────────────────────────────────
    if prefix == "handicap":
        m = _EH_RE.search(out)
        if not m:
            return None
        return _euro_hcap_prob(mat, m.group(1).lower(), int(m.group(2)), int(m.group(3)))

    # A combo that mixes full time with one half ("Double Chance & 1H BTTS") needs the joint chance of the full
    # time score and a half score, which one score grid cannot give. Priced on the full time grid it was wrong by
    # up to 26 points, so it is left to the bookmaker's own price.
    if " & " in prefix and re.search(r"(?:&|\s)\s*(?:1h|2h|1st half|2nd half)\b", prefix):
        return None

    # ── Combo markets (e.g. "1X2 & Total: Home & Under 3.5", "Double Chance & BTTS: 1X & Yes")
    if " & " in out and (
        prefix == "combo" or " & " in prefix or "1x2" in prefix or "double chance" in prefix
    ):
        preds = [_combo_part_pred(part) for part in out.split(" & ")]
        if preds and all(preds):
            return sum(mat[i][j]
                       for i in range(MAX_GOALS + 1) for j in range(MAX_GOALS + 1)
                       if all(fn(i, j) for fn in preds))

    return None


def edge_vs_model(fit: dict | None, label: str, stated_prob: float | None) -> float | None:
    """Positive = model gives higher chance than SportyBet's stated_prob; negative = potential trap."""
    if stated_prob is None:
        return None
    mp = model_prob(fit, label)
    if mp is None:
        return None
    return round(mp - stated_prob, 4)


def _fit_half_event(picks_list: list[dict]) -> tuple[float, float] | None:
    """Directly fit 1st-half (lh_1h, la_1h) when 1H 1X2 and 1H Total 1.5 (or 0.5) odds exist."""
    o_h = o_d = o_a = o_ov = o_un = None
    line_target = None
    for p in picks_list:
        lbl = (p.get("label") or "").lower().strip()
        odds = p.get("odds")
        if not odds or odds <= 1.0:
            continue
        if lbl in ("1h 1x2: home", "1h 1x2: 1"):
            o_h = odds
        elif lbl in ("1h 1x2: draw", "1h 1x2: x"):
            o_d = odds
        elif lbl in ("1h 1x2: away", "1h 1x2: 2"):
            o_a = odds
        elif lbl == "1h total: over 1.5":
            o_ov, line_target = odds, 1
        elif lbl == "1h total: under 1.5":
            o_un, line_target = odds, 1
        elif lbl == "1h total: over 0.5" and line_target is None:
            o_ov, line_target = odds, 0
        elif lbl == "1h total: under 0.5" and line_target is None:
            o_un, line_target = odds, 0
    if not (o_h and o_d and o_a and o_ov and o_un and line_target is not None):
        return None
    th, td, ta = devig.shin((o_h, o_d, o_a))
    t_ov = devig.normalize((o_ov, o_un), method="smart")[0]

    def loss_1h(lh: float, la: float) -> float:
        mat = _score_matrix(lh, la, rho=-0.06)
        ph, pd, pa, _ = _match_probs(lh, la, mat=mat)
        pov = sum(mat[i][j] for i in range(MAX_GOALS + 1) for j in range(MAX_GOALS + 1) if i + j > line_target)
        return (ph - th) ** 2 + (pd - td) ** 2 + (pa - ta) ** 2 + 1.5 * (pov - t_ov) ** 2

    best_lh, best_la, best_err = 0.6, 0.5, 1e9
    for ih_i in range(1, 22, 2):
        lh = ih_i / 10.0
        for ia_i in range(1, 22, 2):
            la = ia_i / 10.0
            err = loss_1h(lh, la)
            if err < best_err:
                best_lh, best_la, best_err = lh, la, err
    for step in (0.05, 0.01):
        improved = True
        while improved:
            improved = False
            for dlh, dla in ((step, 0), (-step, 0), (0, step), (0, -step)):
                nh = min(max(best_lh + dlh, 0.08), 2.5)
                na = min(max(best_la + dla, 0.08), 2.5)
                err = loss_1h(nh, na)
                if err < best_err - 1e-9:
                    best_lh, best_la, best_err = nh, na, err
                    improved = True
    return round(best_lh, 3), round(best_la, 3)


def _devig_by_market(priced: dict) -> dict[str, float]:
    """For non-goal markets (corners, bookings, stats, etc.), compute fair implied
    probabilities by normalizing 1 / odds within each complete (mid, spec) market."""
    groups: dict[tuple, list[tuple[str, float]]] = {}
    for label, v in priced.items():
        mid = v.get("mid")
        odds = v.get("odds")
        if not mid or not odds or odds <= 1.0 or v.get("push") or v.get("cond"):
            continue
        groups.setdefault((mid, v.get("spec") or ""), []).append((label, float(odds)))
    out = {}
    for items in groups.values():
        if len(items) < 2:
            continue
        invs = [(lbl, 1.0 / o) for lbl, o in items]
        total_inv = sum(x for _, x in invs)
        if total_inv >= 1.0 and _is_partition(items, priced):
            probs = devig.normalize([o for _, o in items], method="smart")
            for (lbl, _), p in zip(items, probs):
                out[lbl] = p
    return out


def _is_partition(items, priced) -> bool:
    """True when these outcomes can't overlap and cover every result, the only case where dividing each 1 / odds by
    their sum strips the margin. Overlapping markets (Goal Bounds, Multigoals) and part-listed ones (Correct Score
    up to 4:4) would otherwise get 'fair' chances far from the truth, e.g. 10% for a pick that wins 93% of the time."""
    from . import markets
    union, full = 0, None
    for lbl, _ in items:
        v = priced[lbl]
        info = markets.leg_info(v.get("mid"), v.get("spec") or "", v.get("odesc") or
                                (lbl.split(": ", 1)[1] if ": " in lbl else lbl))
        if not info:
            return sum(1.0 / o for _, o in items) <= 1.30        # unreadable meaning: only a normal-margin market
        if info["win"] & union or info["push"]:
            return False
        union |= info["win"]
        full = (1 << len(markets._GRIDS[info["family"]])) - 1
    return full is not None and union == full


def rank_prob_all(priced: dict) -> dict[str, float]:
    """Return {label: rank_prob} for every label in a priced dict.

    Strips bookmaker market-specific margin from every market:
    - Goal markets (Totals/Unders, Team Totals, Handicaps, Combos, 1H/2H, 1X2, DC, DNB, BTTS)
      are re-priced via the Dixon-Coles Poisson model (with direct 1H fitting when available).
    - Non-goal markets (corners, bookings, shots, fouls, etc.) are de-vigged by normalizing
      1 / odds within each complete market, falling back to raw prob only for single-sided props.
    """
    picks_list = [{"label": k, "prob": v.get("prob"), "odds": v.get("odds")}
                  for k, v in priced.items() if v.get("prob") is not None or v.get("odds") is not None]
    fit = fit_event(picks_list)   # None when 1X2 / O/U 2.5 anchor prices are absent
    if fit is not None:
        h1 = _fit_half_event(picks_list)
        if h1 is not None:
            fit = {**fit, "half_1h": h1}
    devig = _devig_by_market(priced)

    result = {}
    for label, v in priced.items():
        prob = v.get("prob")
        if prob is None:
            continue
        mp = model_prob(fit, label)
        if mp is not None and 0.001 <= mp <= 0.999:
            result[label] = round(mp, 5)
        elif label in devig:
            result[label] = round(max(0.001, min(0.999, devig[label])), 5)
        else:
            result[label] = round(prob, 5)
    return result


# ── Independent Poisson Count Engine (Corners & Bookings) ───────────────────

def _count_pmf(lam: float, max_n: int) -> list[float]:
    lam = max(0.05, float(lam))
    p = [math.exp(-lam)]
    for k in range(1, max_n + 1):
        p.append(p[-1] * lam / k)
    s = sum(p)
    return [x / s for x in p] if s > 0 else p


def _count_matrix(lh: float, la: float, max_n: int = 24) -> list[list[float]]:
    ph = _count_pmf(lh, max_n)
    pa = _count_pmf(la, max_n)
    return [[ph[i] * pa[j] for j in range(max_n + 1)] for i in range(max_n + 1)]


def fit_count_market(picks_list: list[dict], family: str = "corners") -> dict | None:
    """Fit implied Poisson rates (lh, la) for Corners or Bookings from SportyBet's 1X2 + Total lines."""
    fam = family.lower()
    if fam not in ("corners", "bookings"):
        return None
    p_1x2 = {}
    ou_pairs: dict[float, dict[str, tuple[float | None, float | None]]] = {}
    pfx_1x2 = f"{fam} 1x2"
    pfx_tot = f"total {fam}"
    for p in picks_list:
        lbl = (p.get("label") or "").strip()
        if ": " not in lbl:
            continue
        pfx, out = lbl.split(": ", 1)
        plow = pfx.lower().strip()
        olow = out.lower().strip()
        odds, prob = p.get("odds"), p.get("prob")
        if plow == pfx_1x2 and olow in ("home", "draw", "away", "1", "x", "2"):
            key = {"1": "home", "x": "draw", "2": "away"}.get(olow, olow)
            p_1x2[key] = (odds, prob)
        elif plow == pfx_tot:
            m = _TOTAL_RE.search(olow)
            if m:
                ou_pairs.setdefault(float(m.group(2)), {})[m.group(1).lower()] = (odds, prob)

    if len(p_1x2) == 3 and all(p_1x2[k][0] and p_1x2[k][0] > 1.0 for k in ("home", "draw", "away")):
        th, td, ta = devig.shin((p_1x2["home"][0], p_1x2["draw"][0], p_1x2["away"][0]))
    else:
        th = td = ta = None

    anchors: list[tuple[float, float]] = []
    for line, sides in ou_pairs.items():
        if "over" in sides and "under" in sides:
            oo, po = sides["over"]
            ou, pu = sides["under"]
            if oo and oo > 1.0 and ou and ou > 1.0:
                anchors.append((line, devig.normalize((oo, ou), method="smart")[0]))
            elif po is not None and pu is not None and (po + pu) > 0:
                anchors.append((line, po / (po + pu)))
    if not anchors and th is None:
        return None

    max_n = 26 if fam == "corners" else 16
    lo_r, hi_r = (1.5, 11.5) if fam == "corners" else (0.5, 6.0)
    step_c = 1.0 if fam == "corners" else 0.5

    def loss(lh: float, la: float) -> float:
        mat = _count_matrix(lh, la, max_n=max_n)
        err = 0.0
        if th is not None:
            ph = sum(mat[i][j] for i in range(max_n + 1) for j in range(max_n + 1) if i > j)
            pd = sum(mat[i][i] for i in range(max_n + 1))
            pa = max(0.0, 1.0 - ph - pd)
            err += (ph - th) ** 2 + (pd - td) ** 2 + (pa - ta) ** 2
        for line, target_p in anchors:
            pov = sum(mat[i][j] for i in range(max_n + 1) for j in range(max_n + 1) if i + j > line)
            err += 1.5 * (pov - target_p) ** 2
        return err

    best_lh, best_la = (5.0, 4.5) if fam == "corners" else (2.0, 2.2)
    best_err = 1e18
    cur_h = lo_r
    while cur_h <= hi_r + 1e-9:
        cur_a = lo_r
        while cur_a <= hi_r + 1e-9:
            e = loss(cur_h, cur_a)
            if e < best_err:
                best_lh, best_la, best_err = cur_h, cur_a, e
            cur_a += step_c
        cur_h += step_c

    for stp in (0.4, 0.1, 0.03):
        improved = True
        while improved:
            improved = False
            for dlh, dla in ((stp, 0), (-stp, 0), (0, stp), (0, -stp)):
                nh = min(max(best_lh + dlh, 0.4), hi_r + 1.0)
                na = min(max(best_la + dla, 0.4), hi_r + 1.0)
                e = loss(nh, na)
                if e < best_err - 1e-9:
                    best_lh, best_la, best_err = nh, na, e
                    improved = True

    return {
        "family": fam,
        "lh": round(best_lh, 3),
        "la": round(best_la, 3),
        "total": round(best_lh + best_la, 2),
        "max_n": max_n,
    }


def count_market_prob(fit: dict | None, label: str) -> float | None:
    """Compute independent Poisson probability for a Corners or Bookings pick label."""
    if not fit or not label or ": " not in label:
        return None
    fam = fit.get("family") or ""
    pfx, out = label.split(": ", 1)
    plow = pfx.lower().strip()
    olow = out.lower().strip()
    fam_stem = "corner" if fam == "corners" else "booking"
    if fam_stem not in plow:
        return None

    scale = 1.0
    if plow.startswith("1h "):
        plow = plow[3:].strip()
        scale = 0.47
    elif plow.startswith("2h "):
        plow = plow[3:].strip()
        scale = 0.53

    max_n = int(fit.get("max_n") or (26 if fam == "corners" else 16))
    mat = _count_matrix(fit["lh"] * scale, fit["la"] * scale, max_n=max_n)

    if plow == f"{fam} 1x2":
        ph = sum(mat[i][j] for i in range(max_n + 1) for j in range(max_n + 1) if i > j)
        pd = sum(mat[i][i] for i in range(max_n + 1))
        return {"home": ph, "1": ph, "draw": pd, "x": pd, "away": max(0.0, 1.0 - ph - pd), "2": max(0.0, 1.0 - ph - pd)}.get(olow)
    if plow == f"total {fam}":
        m = _TOTAL_RE.search(olow)
        if not m:
            return None
        ov = m.group(1).lower() == "over"
        line = float(m.group(2))
        return sum(mat[i][j] for i in range(max_n + 1) for j in range(max_n + 1) if (i + j > line if ov else i + j < line))
    if plow == f"home {fam}":
        m = _TOTAL_RE.search(olow)
        if not m:
            return None
        ov = m.group(1).lower() == "over"
        line = float(m.group(2))
        return sum(mat[i][j] for i in range(max_n + 1) for j in range(max_n + 1) if (i > line if ov else i < line))
    if plow == f"away {fam}":
        m = _TOTAL_RE.search(olow)
        if not m:
            return None
        ov = m.group(1).lower() == "over"
        line = float(m.group(2))
        return sum(mat[i][j] for i in range(max_n + 1) for j in range(max_n + 1) if (j > line if ov else j < line))
    if plow == f"{fam} odd/even" and olow in ("odd", "even"):
        want_odd = olow == "odd"
        return sum(mat[i][j] for i in range(max_n + 1) for j in range(max_n + 1) if ((i + j) % 2 == 1) == want_odd)
    if "handicap" in plow:
        m = _AH_RE.match(olow)
        if m:
            side, hval = m.group(1).lower(), float(m.group(2))
            p_win = 0.0
            for i in range(max_n + 1):
                for j in range(max_n + 1):
                    diff = (i - j) if side == "home" else (j - i)
                    if diff + hval > 1e-9:
                        p_win += mat[i][j]
            return p_win
        m_eh = _EH_RE.search(olow)
        if m_eh:
            side, hh, aa = m_eh.group(1).lower(), int(m_eh.group(2)), int(m_eh.group(3))
            return sum(
                mat[i][j] for i in range(max_n + 1) for j in range(max_n + 1)
                if (side == "home" and i + hh > j + aa)
                or (side == "draw" and i + hh == j + aa)
                or (side == "away" and j + aa > i + hh)
            )
    return None
