"""SportyBet-Native Reasoning & Better-Odds Engine.

Synthesizes everything pulled from SportyBet (live odds, de-vigged market anchors,
implied Poisson/Gaussian models, line steam, Code Hub consensus, personal calibration,
and Sportradar GISMO form/standings/H2H stats) into:
  1. Combined fair probabilities & expected value (stats + mathematics + market prior),
  2. Transparent pro/con reasoning & trap/contradiction verdicts per pick,
  3. Same-match "better odds" alternatives (safer value & higher-odds EV upgrades),
  4. Pricing-inversion detection via bitmask dominance checks.
"""
from __future__ import annotations

import datetime
import math
import re
from functools import lru_cache
from typing import Any

from . import alternatives, basketball, basketball_model, calibrate, devig as _devig, markets, picks, poisson

_AH_HCP_RE = re.compile(r"^(home|away)\s*[\(]?\s*([+-]?\d+(?:\.\d+)?)\s*[\)]?$", re.I)
_EH_HCP_RE = re.compile(r"^(home|draw|away)\s*\(\s*(\d+)\s*:\s*(\d+)\s*\)$", re.I)
_CUP_TOURNAMENT_WORDS = (
    "cup", "copa", "pokal", "coupe", "coppa", "trophy", "shield",
    "champions", "europa", "conference", "libertadores", "sudamericana",
    "qualif", "friendly", "club world",
)


def _detect_cross_tier(h_sr: dict, a_sr: dict, tournament: str | None = None) -> bool:
    """Detect cup or cross-division fixtures where domestic stats aren't directly comparable."""
    h_st = h_sr.get("standing") or {}
    a_st = a_sr.get("standing") or {}
    h_tid = h_st.get("tournament_id")
    a_tid = a_st.get("tournament_id")
    if h_tid and a_tid and h_tid != a_tid:
        return True
    t_low = (tournament or "").lower()
    if t_low and any(w in t_low for w in _CUP_TOURNAMENT_WORDS) and not (h_tid and a_tid and h_tid == a_tid):
        return True
    return False


def _parse_handicap_side_and_line(label: str, is_bb: bool = False) -> tuple[str | None, float | None]:
    """Return (side: 'home'|'away'|None, handicap_line: float|None) for Football or Basketball handicaps."""
    if not label or ": " not in label:
        return None, None
    pfx, out = label.split(": ", 1)
    plow = pfx.lower().strip()
    if is_bb:
        if "handicap" in plow:
            m = _AH_HCP_RE.match(out.strip())
            if m:
                return m.group(1).lower(), float(m.group(2))
        return None, None
    if plow.startswith(("1h ", "2h ")):
        plow = plow.split(" ", 1)[1].strip()
    out_s = out.strip()
    if plow == "asian handicap":
        m = _AH_HCP_RE.match(out_s)
        if m:
            return m.group(1).lower(), float(m.group(2))
    elif plow == "handicap":
        m = _EH_HCP_RE.match(out_s)
        if m:
            side = m.group(1).lower()
            hh, aa = int(m.group(2)), int(m.group(3))
            if side == "home":
                return "home", float(hh - aa)
            if side == "away":
                return "away", float(aa - hh)
    return None, None

# ---------- what a pick actually backs ----------
# Read from the results the pick wins and refunds on, never from the wording of its name.
_WIN, _PUSH = 2, 1


@lru_cache(maxsize=50_000)
def _grid_lean(family: str, win: int, push: int) -> tuple[str | None, str | None]:
    """(side, goals) for a football, corners or bookings pick.
    side: the pick does better in results where that team comes out on top.
    goals: 'over' if more of them can only help the pick, 'under' if more can only hurt it."""
    cells = markets._GRIDS[family]
    value = {c: _WIN if win >> i & 1 else _PUSH if push >> i & 1 else 0 for i, c in enumerate(cells)}

    home = [v for c, v in value.items() if c[0] + c[2] > c[1] + c[3]]
    away = [v for c, v in value.items() if c[0] + c[2] < c[1] + c[3]]
    diff = sum(home) / len(home) - sum(away) / len(away)
    side = "home" if diff > 1e-9 else "away" if diff < -1e-9 else None

    # Add one to each team in the same half, which keeps the margin and raises the total.
    helps = hurts = False
    for (h1, a1, h2, a2), v in value.items():
        for more in ((h1 + 1, a1 + 1, h2, a2), (h1, a1, h2 + 1, a2 + 1)):
            if more in value:
                helps = helps or value[more] > v
                hurts = hurts or value[more] < v
    goals = "over" if helps and not hurts else "under" if hurts and not helps else None
    return side, goals


@lru_cache(maxsize=50_000)
def _line_lean(metric: str, win: int, push: int) -> tuple[str | None, str | None]:
    """The same for a basketball pick, whose results are a single number (margin, total or one team's score)."""
    if "parity" in metric:
        return None, None
    size = max(win.bit_length(), push.bit_length())
    values = [_WIN if win >> i & 1 else _PUSH if push >> i & 1 else 0 for i in range(size)]
    values.append(0)    # the result just past the last one covered
    full = {"diff": basketball._DIFF_MAX - basketball._DIFF_MIN + 1, "total": basketball._TOT_MAX + 1}
    values = values[:full.get(metric, basketball._TEAM_MAX + 1)]
    steps = [b - a for a, b in zip(values, values[1:])]
    up, down = any(x > 0 for x in steps), any(x < 0 for x in steps)
    trend = "over" if up and not down else "under" if down and not up else None

    if metric == "diff":
        zero = -basketball._DIFF_MIN
        values += [0] * (full["diff"] - len(values))
        diff = sum(values[zero + 1:]) - sum(values[:zero])
        return ("home" if diff > 0 else "away" if diff < 0 else None), None
    if metric == "total":
        return None, trend
    other = {"home": "away", "away": "home"}
    return (metric if trend == "over" else other[metric] if trend == "under" else None), trend


# market name as shown in a pick's label -> market id, for picks that don't carry one
_ID_BY_NAME: dict[str, str] = {}
for _mid, (_family, _name, _handler) in markets.MARKETS.items():
    _ID_BY_NAME.setdefault(_name, _mid)


def pick_lean(label: str, pick: dict[str, Any] | None, is_bb: bool = False) -> tuple[str | None, str | None]:
    """(side, goals) a pick backs: side 'home' / 'away' / None, goals 'over' / 'under' / None."""
    v = pick or {}
    if "win" not in v:      # picks loaded from the database carry ids only, so rebuild the results they win on
        if ": " not in label:
            return None, None
        prefix, desc = label.split(": ", 1)
        desc = v.get("odesc") or desc
        mid = v.get("mid") or ("" if is_bb else _ID_BY_NAME.get(prefix))
        if mid is None:
            return None, None
        names = tuple(n or "" for n in (v.get("team_names") or ("", "")))
        if is_bb:
            v = basketball.leg_info(mid, v.get("spec") or "", desc, names, market_desc=prefix)
        else:
            v = markets.leg_info(mid, v.get("spec") or "", desc, names)
        if not v:
            return None, None
    if is_bb:
        return _line_lean(v.get("metric") or "", v["win"], v.get("push") or 0)
    family = v.get("family")
    if family not in markets.HALF_MAX:      # shots, fouls and so on: goal and result form says nothing about them
        return None, None
    return _grid_lean(family, v["win"], v.get("push") or 0)


# Neutral European football baseline rates (goals per side) used when
# converting team GF/GA rates from Sportradar into attack/defense multipliers.
_LEAGUE_AVG_H = 1.45
_LEAGUE_AVG_A = 1.15
_LEAGUE_AVG_G = 1.30


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _rest_days(last_date_iso: str | None, start_ms: int | None) -> int | None:
    if not last_date_iso or not start_ms:
        return None
    try:
        last_d = datetime.date.fromisoformat(str(last_date_iso)[:10])
        kick_d = datetime.datetime.fromtimestamp(start_ms / 1000.0, datetime.timezone.utc).date()
        return max(0, (kick_d - last_d).days)
    except (ValueError, TypeError, OSError):
        return None


def _side_rates(sr_side: dict, is_home: bool) -> tuple[float | None, float | None, float]:
    """Estimate shrunk (gf_per_game, ga_per_game, weight_0_to_1) from Sportradar cache."""
    if not sr_side:
        return None, None, 0.0
    st = sr_side.get("standing") or {}
    played_v = st.get("played_home" if is_home else "played_away") or 0
    gf_v = st.get("gf_home" if is_home else "gf_away")
    ga_v = st.get("ga_home" if is_home else "ga_away")

    rates_gf: list[tuple[float, float]] = []
    rates_ga: list[tuple[float, float]] = []
    prior_g = _LEAGUE_AVG_H if is_home else _LEAGUE_AVG_A

    # 1. Venue-split standings (most structurally stable)
    if played_v >= 3 and gf_v is not None and ga_v is not None:
        w_st = float(played_v) / (float(played_v) + 6.0)
        rates_gf.append((w_st * (float(gf_v) / played_v) + (1.0 - w_st) * prior_g, 0.55))
        rates_ga.append((w_st * (float(ga_v) / played_v) + (1.0 - w_st) * (_LEAGUE_AVG_A if is_home else _LEAGUE_AVG_H), 0.55))

    # 2. Recent non-friendly match scoring/conceding from team_form_cache
    v_n = sr_side.get("home_n" if is_home else "away_n") or 0
    v_gf = sr_side.get("home_avg_gf" if is_home else "away_avg_gf")
    v_ga = sr_side.get("home_avg_ga" if is_home else "away_avg_ga")
    all_n = sr_side.get("n_recent") or 0
    all_gf = sr_side.get("avg_gf")
    all_ga = sr_side.get("avg_ga")

    if v_n >= 3 and v_gf is not None and v_ga is not None:
        w_v = float(v_n) / (float(v_n) + 4.0)
        rates_gf.append((w_v * float(v_gf) + (1.0 - w_v) * prior_g, 0.30))
        rates_ga.append((w_v * float(v_ga) + (1.0 - w_v) * (_LEAGUE_AVG_A if is_home else _LEAGUE_AVG_H), 0.30))
    if all_n >= 4 and all_gf is not None and all_ga is not None:
        w_a = float(all_n) / (float(all_n) + 6.0)
        rates_gf.append((w_a * float(all_gf) + (1.0 - w_a) * prior_g, 0.25))
        rates_ga.append((w_a * float(all_ga) + (1.0 - w_a) * _LEAGUE_AVG_G, 0.25))

    if not rates_gf:
        return None, None, 0.0
    tot_w = sum(w for _, w in rates_gf)
    gf_est = sum(val * w for val, w in rates_gf) / tot_w
    ga_est = sum(val * w for val, w in rates_ga) / tot_w
    strength = min(1.0, tot_w / 0.85)
    return round(gf_est, 4), round(ga_est, 4), round(strength, 3)


def both_teams_known(sr_ctx: dict | None, is_bb: bool = False) -> bool:
    """True when the saved stats say something about both teams, which is what a stats based pick needs."""
    if is_bb:
        return _stats_basketball_fit(sr_ctx, None)[0] is not None
    return _stats_football_fit(sr_ctx)[0] is not None


def _stats_football_fit(
    sr_ctx: dict | None,
    start_ms: int | None = None,
    dc_fit: dict | None = None,
    cross_tier: bool = False,
) -> tuple[dict | None, float]:
    """Build an independent (lh, la) fit purely from SportyBet's Sportradar stats (and optional DC fit)."""
    h_sr = (sr_ctx or {}).get("home") or {}
    a_sr = (sr_ctx or {}).get("away") or {}
    h2h = (sr_ctx or {}).get("h2h_summary") or {}
    h2h_rates = (sr_ctx or {}).get("h2h_rates") or {}

    h_gf, h_ga, h_str = _side_rates(h_sr, is_home=True)
    a_gf, a_ga, a_str = _side_rates(a_sr, is_home=False)

    if h_gf is None or a_gf is None:
        # Stats for one team say nothing about how the two compare: the other side would be a league average, and the
        # "edge" would come from that guess. So one sided stats count as none (the historic model below still may).
        h_gf = a_gf = None

    evidence = 0.0
    if h_sr.get("found") and (h_sr.get("n_recent") or 0) >= 4:
        evidence += 0.25
    if a_sr.get("found") and (a_sr.get("n_recent") or 0) >= 4:
        evidence += 0.25
    if ((h_sr.get("standing") or {}).get("played_home") or 0) >= 3:
        evidence += 0.20
    if ((a_sr.get("standing") or {}).get("played_away") or 0) >= 3:
        evidence += 0.20
    if (h2h.get("total") or 0) >= 3:
        evidence += 0.10
    evidence = round(min(1.0, evidence), 3) if h_gf is not None else 0.0

    stat_fit = None
    if h_gf is not None:
        eff_h_gf = h_gf if h_gf is not None else _LEAGUE_AVG_H
        eff_h_ga = h_ga if h_ga is not None else _LEAGUE_AVG_A
        eff_a_gf = a_gf if a_gf is not None else _LEAGUE_AVG_A
        eff_a_ga = a_ga if a_ga is not None else _LEAGUE_AVG_H

        if cross_tier:
            # Cross-division / cup games: regress raw scoring rates 35% toward league baseline
            eff_h_gf = 0.65 * eff_h_gf + 0.35 * _LEAGUE_AVG_H
            eff_h_ga = 0.65 * eff_h_ga + 0.35 * _LEAGUE_AVG_A
            eff_a_gf = 0.65 * eff_a_gf + 0.35 * _LEAGUE_AVG_A
            eff_a_ga = 0.65 * eff_a_ga + 0.35 * _LEAGUE_AVG_H

        # Attack vs opponent defense normalized around league average
        lh = (eff_h_gf * eff_a_ga) / _LEAGUE_AVG_H
        la = (eff_a_gf * eff_h_ga) / _LEAGUE_AVG_A

        if h_sr.get("form_5") is not None:
            lh *= _clamp(float(h_sr["form_5"]), 0.75, 1.30) ** 0.20
        if a_sr.get("form_5") is not None:
            la *= _clamp(float(a_sr["form_5"]), 0.75, 1.30) ** 0.20

        h_rest = _rest_days(h_sr.get("last_match_date"), start_ms)
        a_rest = _rest_days(a_sr.get("last_match_date"), start_ms)
        if h_rest is not None and a_rest is not None:
            if h_rest <= 3 and a_rest >= 6:
                lh *= 0.96
            elif a_rest <= 3 and h_rest >= 6:
                la *= 0.96

        # Mild H2H scoring-tempo nudge when >= 3 H2H matches exist
        if (h2h.get("total") or 0) >= 3 and h2h_rates.get("avg_goals") is not None:
            cur_tot = max(0.5, lh + la)
            target_tot = 0.88 * cur_tot + 0.12 * _clamp(float(h2h_rates["avg_goals"]), 1.0, 4.5)
            scale = target_tot / cur_tot
            lh *= scale
            la *= scale

        # Mild shot-on-target & possession dominance adjustment from season_uniqueteamstats
        h_ss = h_sr.get("season_stats") or {}
        a_ss = a_sr.get("season_stats") or {}
        if h_ss.get("shots_on_goal_avg") and a_ss.get("shots_on_goal_avg"):
            s_ratio = float(h_ss["shots_on_goal_avg"]) / max(1.5, float(a_ss["shots_on_goal_avg"]))
            lh *= _clamp(s_ratio ** 0.08, 0.94, 1.06)
            la *= _clamp((1.0 / max(0.3, s_ratio)) ** 0.08, 0.94, 1.06)

        # Attacking dominance bias when stats show a clear mismatch (skip for unverified cross-tier clubs)
        if not cross_tier:
            h_f5 = float(h_sr["form_5"]) if h_sr.get("form_5") is not None else 1.0
            a_f5 = float(a_sr["form_5"]) if a_sr.get("form_5") is not None else 1.0
            if lh / max(0.3, la) >= 2.0 and (eff_h_gf >= 1.9 or h_f5 >= 1.10) and (eff_a_ga >= 1.35 or a_f5 <= 0.92):
                lh *= 1.08
                la *= 0.94
            elif la / max(0.3, lh) >= 2.0 and (eff_a_gf >= 1.8 or a_f5 >= 1.10) and (eff_h_ga >= 1.35 or h_f5 <= 0.92):
                la *= 1.08
                lh *= 0.94

        lh = round(_clamp(lh, 0.20, 5.0), 4)
        la = round(_clamp(la, 0.20, 5.0), 4)
        stat_fit = {
            "lh": lh,
            "la": la,
            "total_xg": round(lh + la, 2),
            "strength": round(0.5 * (h_str + a_str), 3),
        }

    if dc_fit and stat_fit:
        lh = round(_clamp(0.65 * dc_fit["lh"] + 0.35 * stat_fit["lh"], 0.20, 5.0), 4)
        la = round(_clamp(0.65 * dc_fit["la"] + 0.35 * stat_fit["la"], 0.20, 5.0), 4)
        stat_fit = {"lh": lh, "la": la, "total_xg": round(lh + la, 2), "strength": 1.0}
        evidence = max(evidence, 0.85)
    elif dc_fit and not stat_fit:
        stat_fit = {"lh": dc_fit["lh"], "la": dc_fit["la"], "total_xg": round(dc_fit["lh"] + dc_fit["la"], 2), "strength": 0.9}
        evidence = max(evidence, 0.75)

    return stat_fit, evidence


def _stats_count_market_fit(sr_ctx: dict | None, picks_list: list[dict], family: str) -> dict[str, Any]:
    """Fit independent Corners or Bookings Poisson models from Sportradar season/discipline stats + SportyBet lines."""
    mkt_fit = poisson.fit_count_market(picks_list, family=family)
    h_sr = (sr_ctx or {}).get("home") or {}
    a_sr = (sr_ctx or {}).get("away") or {}
    h_ss = h_sr.get("season_stats") or {}
    a_ss = a_sr.get("season_stats") or {}
    stat_fit = None
    evidence = 0.0

    if family == "corners":
        hc = h_ss.get("corner_kicks_avg")
        ac = a_ss.get("corner_kicks_avg")
        if hc is not None:
            evidence += 0.45
        if ac is not None:
            evidence += 0.45
        if hc is not None or ac is not None:
            ch = float(hc) if hc is not None else 5.0
            ca = float(ac) if ac is not None else 4.3
            # Adjust for home corner advantage (+0.35 / -0.25) & shots/possession pressure
            ch += 0.35
            ca = max(1.5, ca - 0.25)
            h_sog = float(h_ss.get("shots_on_goal_avg") or 4.5)
            a_sog = float(a_ss.get("shots_on_goal_avg") or 4.0)
            ch *= _clamp((h_sog / 4.5) ** 0.12, 0.92, 1.08)
            ca *= _clamp((a_sog / 4.2) ** 0.12, 0.92, 1.08)
            if h_ss.get("ball_possession_avg") and a_ss.get("ball_possession_avg"):
                poss_d = (float(h_ss["ball_possession_avg"]) - float(a_ss["ball_possession_avg"])) / 100.0
                ch *= _clamp(1.0 + 0.15 * poss_d, 0.90, 1.10)
                ca *= _clamp(1.0 - 0.15 * poss_d, 0.90, 1.10)
            stat_fit = {
                "family": "corners",
                "lh": round(_clamp(ch, 1.2, 12.0), 3),
                "la": round(_clamp(ca, 1.2, 12.0), 3),
                "total": round(_clamp(ch, 1.2, 12.0) + _clamp(ca, 1.2, 12.0), 2),
                "max_n": 26,
            }
            if h_ss.get("shots_on_goal_avg") and a_ss.get("shots_on_goal_avg"):
                evidence += 0.10

    elif family == "bookings":
        h_disc = h_sr.get("discipline") or {}
        a_disc = a_sr.get("discipline") or {}
        hy = ((h_disc.get("yellow_avg") or {}).get("home")) or ((h_disc.get("yellow_avg") or {}).get("total")) or h_ss.get("yellow_cards_avg")
        ay = ((a_disc.get("yellow_avg") or {}).get("away")) or ((a_disc.get("yellow_avg") or {}).get("total")) or a_ss.get("yellow_cards_avg")
        hr = ((h_disc.get("red_avg") or {}).get("home")) or ((h_disc.get("red_avg") or {}).get("total")) or h_ss.get("red_cards_avg") or 0.0
        ar = ((a_disc.get("red_avg") or {}).get("away")) or ((a_disc.get("red_avg") or {}).get("total")) or a_ss.get("red_cards_avg") or 0.0
        if hy is not None:
            evidence += 0.45
        if ay is not None:
            evidence += 0.45
        if hy is not None or ay is not None:
            # SportyBet booking points weight: yellow = 1, red = 2 (max 3 per player)
            bh = (float(hy) if hy is not None else 1.8) + 2.0 * float(hr)
            ba = (float(ay) if ay is not None else 2.0) + 2.0 * float(ar)
            if h_ss.get("freekicks_avg") and a_ss.get("freekicks_avg"):
                evidence += 0.10
            stat_fit = {
                "family": "bookings",
                "lh": round(_clamp(bh, 0.5, 6.5), 3),
                "la": round(_clamp(ba, 0.5, 6.5), 3),
                "total": round(_clamp(bh, 0.5, 6.5) + _clamp(ba, 0.5, 6.5), 2),
                "max_n": 16,
            }

    if evidence < 0.9:                          # one team only (0.45 each): the other side would be a guess
        stat_fit, evidence = None, 0.0
    evidence = round(min(1.0, evidence), 3)
    reasoned_fit = mkt_fit
    if mkt_fit and stat_fit and evidence > 0:
        w = min(0.40, 0.40 * evidence)
        rlh = round((1.0 - w) * mkt_fit["lh"] + w * stat_fit["lh"], 3)
        rla = round((1.0 - w) * mkt_fit["la"] + w * stat_fit["la"], 3)
        reasoned_fit = {**mkt_fit, "lh": rlh, "la": rla, "total": round(rlh + rla, 2)}
    elif stat_fit and not mkt_fit:
        reasoned_fit = stat_fit
    return {"mkt": mkt_fit, "stat": stat_fit, "reasoned": reasoned_fit, "evidence": evidence}


def _stats_basketball_fit(sr_ctx: dict | None, mkt_fit: dict | None) -> tuple[dict | None, float]:
    """Build a Gaussian basketball stat fit from Sportradar scoring/conceded averages and form."""
    h_sr = (sr_ctx or {}).get("home") or {}
    a_sr = (sr_ctx or {}).get("away") or {}
    evidence = 0.0
    if h_sr.get("found") and (h_sr.get("n_recent") or 0) >= 3:
        evidence += 0.30
    elif h_sr.get("found"):
        evidence += 0.15
    if a_sr.get("found") and (a_sr.get("n_recent") or 0) >= 3:
        evidence += 0.30
    elif a_sr.get("found"):
        evidence += 0.15
    if h_sr.get("standing"):
        evidence += 0.20
    if a_sr.get("standing"):
        evidence += 0.20
    evidence = round(min(1.0, evidence), 3)

    h_gf = h_sr.get("home_avg_gf") if (h_sr.get("home_n") or 0) >= 3 and h_sr.get("home_avg_gf") is not None else h_sr.get("avg_gf")
    h_ga = h_sr.get("home_avg_ga") if (h_sr.get("home_n") or 0) >= 3 and h_sr.get("home_avg_ga") is not None else h_sr.get("avg_ga")
    a_gf = a_sr.get("away_avg_gf") if (a_sr.get("away_n") or 0) >= 3 and a_sr.get("away_avg_gf") is not None else a_sr.get("avg_gf")
    a_ga = a_sr.get("away_avg_ga") if (a_sr.get("away_n") or 0) >= 3 and a_sr.get("away_avg_ga") is not None else a_sr.get("avg_ga")

    if any(gf is None and sr.get("form_5") is None for gf, sr in ((h_gf, h_sr), (a_gf, a_sr))):
        return None, 0.0                        # both teams or nothing, as in football

    sig_diff = mkt_fit["sigma_diff"] if mkt_fit else basketball_model.DEFAULT_SIGMA_DIFF
    sig_total = mkt_fit["sigma_total"] if mkt_fit else basketball_model.DEFAULT_SIGMA_TOTAL
    base_tot = mkt_fit["mu_total"] if (mkt_fit and mkt_fit.get("has_total") and mkt_fit.get("mu_total")) else None

    if h_gf is not None and h_ga is not None and a_gf is not None and a_ga is not None:
        proj_h = 0.5 * (float(h_gf) + float(a_ga))
        proj_a = 0.5 * (float(a_gf) + float(h_ga))
        stat_tot = proj_h + proj_a
        split = (h_sr.get("home_n") or 0) >= 3 and (a_sr.get("away_n") or 0) >= 3
        stat_diff = (proj_h - proj_a) + (0.0 if split else 2.2)     # home and away averages already hold the home edge
    else:
        stat_tot = base_tot if base_tot is not None else 210.0
        stat_diff = mkt_fit["mu_diff"] if (mkt_fit and mkt_fit.get("has_margin")) else 2.2

    h_st = h_sr.get("standing") or {}
    a_st = a_sr.get("standing") or {}
    if h_st.get("played") and a_st.get("played") and h_st.get("gd") is not None and a_st.get("gd") is not None:
        h_net = float(h_st["gd"]) / max(1, int(h_st["played"]))
        a_net = float(a_st["gd"]) / max(1, int(a_st["played"]))
        stat_diff = 0.65 * stat_diff + 0.35 * ((h_net - a_net) + 2.2)

    else:                                       # the NBA table has no points difference: use the season's points
        nets = [ss["points_scored_avg"] - ss["points_allowed_avg"] for ss in (h_sr.get("season_stats") or {}, a_sr.get("season_stats") or {})
                if ss.get("points_scored_avg") is not None and ss.get("points_allowed_avg") is not None]
        if len(nets) == 2:
            stat_diff = 0.65 * stat_diff + 0.35 * ((nets[0] - nets[1]) + 2.2)

    h_f5 = float(h_sr["form_5"]) if h_sr.get("form_5") is not None else 1.0
    a_f5 = float(a_sr["form_5"]) if a_sr.get("form_5") is not None else 1.0
    stat_diff += _clamp((h_f5 - a_f5) * 14.0, -4.5, 4.5)
    stat_diff = _clamp(stat_diff, -28.0, 28.0)

    if base_tot is not None:
        # Anchor stat_tot toward the league market total to avoid pace/tier drift
        stat_tot = 0.45 * stat_tot + 0.55 * base_tot

    mu_home = 0.5 * (stat_tot + stat_diff)
    mu_away = 0.5 * (stat_tot - stat_diff)
    sig_team = 0.5 * math.sqrt(sig_total ** 2 + sig_diff ** 2)
    p_home = basketball_model.norm_cdf(stat_diff / sig_diff)
    stat_fit = {
        "has_margin": True,
        "has_total": bool(base_tot is not None or (h_gf is not None and a_gf is not None)),
        "mu_diff": round(stat_diff, 2),
        "sigma_diff": sig_diff,
        "mu_total": round(stat_tot, 2),
        "sigma_total": sig_total,
        "mu_home": round(mu_home, 2),
        "mu_away": round(mu_away, 2),
        "sigma_team": round(sig_team, 2),
        "p_home": round(p_home, 4),
        "p_away": round(1.0 - p_home, 4),
        "fair_spread_home": round(-stat_diff, 1),
    }
    return stat_fit, evidence


def _apply_lineup_adjustments(
    fit: dict | None,
    lineup_ctx: dict | None,
    is_bb: bool = False,
) -> tuple[dict | None, list[str]]:
    """Hook for Sportradar starting-lineup / absence impact once lineup data is supplied."""
    if not fit or not lineup_ctx:
        return fit, []
    notes: list[str] = []
    h_mult = float(lineup_ctx.get("home_mult", 1.0) or 1.0)
    a_mult = float(lineup_ctx.get("away_mult", 1.0) or 1.0)
    if h_mult == 1.0 and a_mult == 1.0:
        return fit, notes
    out = dict(fit)
    if is_bb:
        h_adj = float(lineup_ctx.get("home_pts_adj", 0.0) or 0.0)
        a_adj = float(lineup_ctx.get("away_pts_adj", 0.0) or 0.0)
        if out.get("mu_diff") is not None:
            out["mu_diff"] = round(out["mu_diff"] + h_adj - a_adj, 2)
            out["fair_spread_home"] = round(-out["mu_diff"], 1)
            out["p_home"] = round(basketball_model.norm_cdf(out["mu_diff"] / out["sigma_diff"]), 4)
            out["p_away"] = round(1.0 - out["p_home"], 4)
        if out.get("mu_total") is not None:
            out["mu_total"] = round(out["mu_total"] + h_adj + a_adj, 2)
    else:
        out["lh"] = round(_clamp(out["lh"] * h_mult, 0.20, 5.0), 4)
        out["la"] = round(_clamp(out["la"] * a_mult, 0.20, 5.0), 4)
        out["total_xg"] = round(out["lh"] + out["la"], 2)
    if lineup_ctx.get("warning"):
        notes.append(str(lineup_ctx["warning"]))
    return out, notes


def synthesize_match_model(
    priced: dict[str, dict[str, Any]],
    sr_ctx: dict | None = None,
    start_ms: int | None = None,
    sport_id: str = "sr:sport:1",
    dc_fit: dict | None = None,
    tournament: str | None = None,
    lineup_ctx: dict | None = None,
) -> dict[str, Any]:
    """Build the unified match model from SportyBet odds + Sportradar stats."""
    picks_list = [
        {"label": k, "prob": v.get("prob"), "odds": v.get("odds")}
        for k, v in priced.items()
        if v.get("prob") is not None or v.get("odds") is not None
    ]
    is_bb = sport_id == "sr:sport:2"
    lineup = lineup_ctx or (sr_ctx or {}).get("lineup")

    has_masks = bool(priced) and all("win" in v for v in priced.values() if not v.get("cond"))
    if is_bb:
        mkt_fit = basketball_model.fit_event(picks_list)
        devig = basketball_model._devig_by_market(priced) if hasattr(basketball_model, "_devig_by_market") else {}
        stat_fit, evidence = _stats_basketball_fit(sr_ctx, mkt_fit)
        reasoned_fit = mkt_fit
        if mkt_fit and stat_fit and evidence > 0:
            w_stat = min(0.25, 0.25 * evidence)
            mu_diff = round((1.0 - w_stat) * (mkt_fit["mu_diff"] or 0.0) + w_stat * (stat_fit["mu_diff"] or 0.0), 2)
            mu_tot = round((1.0 - w_stat) * (mkt_fit["mu_total"] or stat_fit["mu_total"]) + w_stat * stat_fit["mu_total"], 2)
            sig_diff, sig_tot = mkt_fit["sigma_diff"], mkt_fit["sigma_total"]
            mu_home = round(0.5 * (mu_tot + mu_diff), 2) if mkt_fit.get("has_total") else None
            mu_away = round(0.5 * (mu_tot - mu_diff), 2) if mkt_fit.get("has_total") else None
            p_home = basketball_model.norm_cdf(mu_diff / sig_diff) if mkt_fit.get("has_margin") else stat_fit["p_home"]
            reasoned_fit = {
                **mkt_fit,
                "mu_diff": mu_diff if mkt_fit.get("has_margin") else stat_fit["mu_diff"],
                "mu_total": mu_tot if mkt_fit.get("has_total") else stat_fit["mu_total"],
                "mu_home": mu_home,
                "mu_away": mu_away,
                "p_home": round(p_home, 4),
                "p_away": round(1.0 - p_home, 4),
                "fair_spread_home": round(-mu_diff, 1) if mkt_fit.get("has_margin") else stat_fit["fair_spread_home"],
            }
        elif stat_fit and not mkt_fit:
            reasoned_fit = stat_fit

        reasoned_fit, lineup_notes = _apply_lineup_adjustments(reasoned_fit, lineup, is_bb=True)
        h_sr = (sr_ctx or {}).get("home") or {}
        a_sr = (sr_ctx or {}).get("away") or {}
        ref = reasoned_fit or mkt_fit or stat_fit
        fav_side = None
        fav_prob = None
        fav_diff = None
        if ref and ref.get("p_home") is not None:
            fav_side = "home" if ref["p_home"] >= 0.5 else "away"
            fav_prob = max(ref["p_home"], 1.0 - ref["p_home"])
            fav_diff = abs(ref.get("mu_diff") or 0.0)
        fav_sr = (h_sr if fav_side == "home" else a_sr) if fav_side else {}
        fav_f5 = fav_sr.get("form_5")
        is_heavy_fav = bool(
            (fav_prob is not None and fav_prob >= 0.72)
            or (fav_diff is not None and fav_diff >= 8.5)
            or (fav_prob is not None and fav_prob >= 0.64 and fav_f5 is not None and float(fav_f5) >= 1.12)
        )
        return {
            "sport_id": sport_id,
            "is_bb": True,
            "mkt_fit": mkt_fit,
            "stat_fit": stat_fit,
            "reasoned_fit": reasoned_fit,
            "devig": devig,
            "evidence_depth": evidence,
            "sr_ctx": sr_ctx or {},
            "lineup_notes": lineup_notes,
            "dominance": {
                "fav_side": fav_side,
                "fav_prob": round(fav_prob, 4) if fav_prob is not None else None,
                "fav_diff": round(fav_diff, 2) if fav_diff is not None else None,
                "fav_form5": fav_f5,
                "is_heavy_fav": is_heavy_fav,
            },
            "inversions": alternatives.consistency_check(priced) if has_masks else [],
        }

    h_sr = (sr_ctx or {}).get("home") or {}
    a_sr = (sr_ctx or {}).get("away") or {}
    cross_tier = _detect_cross_tier(h_sr, a_sr, tournament=tournament)

    mkt_fit = poisson.fit_event(picks_list)
    if mkt_fit is not None:
        h1 = poisson._fit_half_event(picks_list)
        if h1 is not None:
            mkt_fit = {**mkt_fit, "half_1h": h1}
    devig = poisson._devig_by_market(priced)
    stat_fit, evidence = _stats_football_fit(sr_ctx, start_ms=start_ms, dc_fit=dc_fit, cross_tier=cross_tier)

    reasoned_fit = None
    if mkt_fit and stat_fit and evidence > 0:
        # Shrink stats weight on cross-tier cup ties when market odds diverge sharply from raw stats
        div_cup = cross_tier and abs((mkt_fit["lh"] - mkt_fit["la"]) - (stat_fit["lh"] - stat_fit["la"])) >= 0.8
        mismatch = (not cross_tier) and abs(stat_fit["lh"] - stat_fit["la"]) >= 1.0 and evidence >= 0.7
        cap_w = 0.22 if div_cup else (0.45 if mismatch else 0.38)
        w_stat = min(cap_w, cap_w * evidence)
        lh = round(_clamp((1.0 - w_stat) * mkt_fit["lh"] + w_stat * stat_fit["lh"], 0.20, 5.0), 4)
        la = round(_clamp((1.0 - w_stat) * mkt_fit["la"] + w_stat * stat_fit["la"], 0.20, 5.0), 4)
        reasoned_fit = {"lh": lh, "la": la, "total_xg": round(lh + la, 2)}
        if "half_1h" in mkt_fit:
            reasoned_fit["half_1h"] = mkt_fit["half_1h"]
    elif mkt_fit:
        reasoned_fit = mkt_fit
    elif stat_fit:
        reasoned_fit = stat_fit

    reasoned_fit, lineup_notes = _apply_lineup_adjustments(reasoned_fit, lineup, is_bb=False)

    # Apply usual-XI signals (market value mismatch & minutes/rotation) & confirmed XI missing-star penalties
    h_sr = (sr_ctx or {}).get("home") or {}
    a_sr = (sr_ctx or {}).get("away") or {}
    h_ul = h_sr.get("usual_lineup") or {}
    a_ul = a_sr.get("usual_lineup") or {}
    match_intel = (sr_ctx or {}).get("match_intel") or {}
    missing_stars = match_intel.get("missing_stars") or {"home": [], "away": []}
    if reasoned_fit and (h_ul or a_ul or missing_stars.get("home") or missing_stars.get("away")):
        rlh, rla = reasoned_fit["lh"], reasoned_fit["la"]
        h_mv = h_ul.get("total_market_value_m")
        a_mv = a_ul.get("total_market_value_m")
        if h_mv and a_mv and h_mv > 0 and a_mv > 0:
            if h_mv / a_mv >= 3.0:
                rlh *= min(1.09, 1.0 + 0.03 * math.log10(h_mv / a_mv))
                rla *= 0.94
            elif a_mv / h_mv >= 3.0:
                rla *= min(1.09, 1.0 + 0.03 * math.log10(a_mv / h_mv))
                rlh *= 0.94
        if h_ul.get("avg_minutes") is not None:
            if float(h_ul["avg_minutes"]) < 220.0:
                rlh *= 0.94
            elif float(h_ul["avg_minutes"]) >= 380.0 and (h_ul.get("n_starters") or 0) >= 11:
                rlh *= 1.02
        if a_ul.get("avg_minutes") is not None:
            if float(a_ul["avg_minutes"]) < 220.0:
                rla *= 0.94
            elif float(a_ul["avg_minutes"]) >= 380.0 and (a_ul.get("n_starters") or 0) >= 11:
                rla *= 1.02
        # Confirmed matchday starting XI missing key scorers / starters from match_squads
        hw_miss = sum(int(m.get("weight", 1)) for m in (missing_stars.get("home") or []))
        aw_miss = sum(int(m.get("weight", 1)) for m in (missing_stars.get("away") or []))
        if hw_miss >= 2:
            rlh *= max(0.82, 1.0 - 0.04 * hw_miss)
        if aw_miss >= 2:
            rla *= max(0.82, 1.0 - 0.04 * aw_miss)
        rlh = round(_clamp(rlh, 0.20, 5.0), 4)
        rla = round(_clamp(rla, 0.20, 5.0), 4)
        reasoned_fit = {**reasoned_fit, "lh": rlh, "la": rla, "total_xg": round(rlh + rla, 2)}

    corners_fit = _stats_count_market_fit(sr_ctx, picks_list, "corners")
    bookings_fit = _stats_count_market_fit(sr_ctx, picks_list, "bookings")

    # Compute match dominance profile so deep underdog handicaps & high-scoring favorites are biased smartly
    p_h_mkt = poisson.model_prob(mkt_fit, "1X2: Home") if mkt_fit else None
    p_a_mkt = poisson.model_prob(mkt_fit, "1X2: Away") if mkt_fit else None
    if p_h_mkt is None and "1X2: Home" in priced and "1X2: Away" in priced and "1X2: Draw" in priced:
        invs = [1.0 / priced[x]["odds"] for x in ("1X2: Home", "1X2: Draw", "1X2: Away") if priced[x].get("odds", 0) > 1.0]
        if len(invs) == 3:
            s_inv = sum(invs)
            p_h_mkt, p_a_mkt = invs[0] / s_inv, invs[2] / s_inv

    ref_fit = reasoned_fit or mkt_fit or stat_fit
    fav_side = None
    fav_prob = None
    fav_xg = None
    if ref_fit:
        fav_side = "home" if ref_fit["lh"] >= ref_fit["la"] else "away"
        fav_xg = ref_fit["lh"] if fav_side == "home" else ref_fit["la"]
    if p_h_mkt is not None and p_a_mkt is not None:
        fav_side = "home" if p_h_mkt >= p_a_mkt else "away"
        fav_prob = max(p_h_mkt, p_a_mkt)

    fav_sr = (h_sr if fav_side == "home" else a_sr) if fav_side else {}
    dog_sr = (a_sr if fav_side == "home" else h_sr) if fav_side else {}
    fav_ul = (fav_sr.get("usual_lineup") or {}) if fav_sr else {}
    dog_ul = (dog_sr.get("usual_lineup") or {}) if dog_sr else {}
    fav_xi_m = fav_ul.get("total_market_value_m")
    dog_xi_m = dog_ul.get("total_market_value_m")
    xi_dominance = bool(fav_xi_m and dog_xi_m and dog_xi_m > 0 and (fav_xi_m / dog_xi_m) >= 3.0)
    fav_gf = fav_sr.get("avg_gf")
    fav_f5 = fav_sr.get("form_5")
    dog_ga = dog_sr.get("avg_ga")
    is_heavy_fav = bool(
        (fav_prob is not None and fav_prob >= 0.68)
        or (fav_xg is not None and fav_xg >= 2.15)
        or (fav_gf is not None and float(fav_gf) >= 2.0 and fav_f5 is not None and float(fav_f5) >= 1.10)
        or (xi_dominance and fav_prob is not None and fav_prob >= 0.60)
    )
    dominance = {
        "fav_side": fav_side,
        "fav_prob": round(fav_prob, 4) if fav_prob is not None else None,
        "fav_xg": round(fav_xg, 3) if fav_xg is not None else None,
        "fav_gf": fav_gf,
        "fav_form5": fav_f5,
        "dog_ga": dog_ga,
        "fav_xi_m": fav_xi_m,
        "dog_xi_m": dog_xi_m,
        "fav_formation": fav_ul.get("formation") or "",
        "is_heavy_fav": is_heavy_fav,
    }

    has_masks = bool(priced) and all("win" in v for v in priced.values() if not v.get("cond"))
    return {
        "sport_id": sport_id,
        "is_bb": False,
        "mkt_fit": mkt_fit,
        "stat_fit": stat_fit,
        "reasoned_fit": reasoned_fit,
        "devig": devig,
        "evidence_depth": evidence,
        "sr_ctx": sr_ctx or {},
        "cross_tier": cross_tier,
        "lineup_notes": lineup_notes,
        "missing_stars": missing_stars,
        "corners_fit": corners_fit,
        "bookings_fit": bookings_fit,
        "dominance": dominance,
        "inversions": alternatives.consistency_check(priced) if has_masks else [],
    }


def _stat_alignment_notes(
    label: str,
    sr_ctx: dict,
    stat_fit: dict | None,
    mkt_fit: dict | None,
    is_bb: bool = False,
    pick: dict[str, Any] | None = None,
) -> tuple[list[str], list[str], float]:
    """Generate human-readable pro/con stat notes and a small bounded signal for non-Poisson picks."""
    pros: list[str] = []
    cons: list[str] = []
    nudge = 0.0
    h = sr_ctx.get("home") or {}
    a = sr_ctx.get("away") or {}
    h_st = h.get("standing") or {}
    a_st = a.get("standing") or {}
    h2h = sr_ctx.get("h2h_summary") or {}
    h2h_rates = sr_ctx.get("h2h_rates") or {}
    low = (label or "").lower()

    side, goals = pick_lean(label, pick, is_bb=is_bb)
    is_home, is_away = side == "home", side == "away"
    is_over, is_under = goals == "over", goals == "under"
    if not is_bb and (pick or {}).get("family") not in (None, *markets.HALF_MAX):
        return pros, cons, nudge

    h_ul = h.get("usual_lineup") or {}
    a_ul = a.get("usual_lineup") or {}
    h_mv = h_ul.get("total_market_value_m")
    a_mv = a_ul.get("total_market_value_m")
    intel = sr_ctx.get("match_intel") or {}
    miss = intel.get("missing_stars") or {}

    if not is_bb and "corner" in low:
        h_ss = h.get("season_stats") or {}
        a_ss = a.get("season_stats") or {}
        hc, ac = h_ss.get("corner_kicks_avg"), a_ss.get("corner_kicks_avg")
        if hc is not None and ac is not None:
            tot_c = float(hc) + float(ac)
            if is_over and tot_c >= 10.2:
                pros.append(f"High corner pace (H {hc:.1f} + A {ac:.1f} = {tot_c:.1f}/g)")
                nudge += 0.012
            elif is_under and tot_c <= 8.5:
                pros.append(f"Low corner pace (H {hc:.1f} + A {ac:.1f} = {tot_c:.1f}/g)")
                nudge += 0.012
            elif is_home and float(hc) >= float(ac) + 1.5:
                pros.append(f"Home wins corner volume ({hc:.1f} vs {ac:.1f}/g)")
                nudge += 0.010
            elif is_away and float(ac) >= float(hc) + 1.5:
                pros.append(f"Away wins corner volume ({ac:.1f} vs {hc:.1f}/g)")
                nudge += 0.010
        return pros, cons, _clamp(nudge, -0.025, 0.025)

    if not is_bb and "booking" in low:
        h_disc = h.get("discipline") or {}
        a_disc = a.get("discipline") or {}
        h_ss = h.get("season_stats") or {}
        a_ss = a.get("season_stats") or {}
        hy = ((h_disc.get("yellow_avg") or {}).get("home")) or h_ss.get("yellow_cards_avg")
        ay = ((a_disc.get("yellow_avg") or {}).get("away")) or a_ss.get("yellow_cards_avg")
        if hy is not None and ay is not None:
            tot_y = float(hy) + float(ay)
            ref = (intel.get("referee") or {}).get("name")
            ref_txt = f" · Ref: {ref}" if ref else ""
            if is_over and tot_y >= 4.0:
                pros.append(f"High card tempo (H {hy:.1f} + A {ay:.1f} yellows/g{ref_txt})")
                nudge += 0.012
            elif is_under and tot_y <= 3.1:
                pros.append(f"Clean discipline (H {hy:.1f} + A {ay:.1f} yellows/g{ref_txt})")
                nudge += 0.012
        return pros, cons, _clamp(nudge, -0.025, 0.025)

    if is_home:
        if miss.get("home"):
            names = ", ".join(m["name"] for m in miss["home"][:2])
            cons.append(f"Confirmed XI alert: Home missing {names}")
            nudge -= 0.015
        if h.get("form_5") is not None:
            f5 = float(h["form_5"])
            if f5 >= 1.10:
                pros.append(f"Home recent form strong ({f5:.2f})")
                nudge += 0.012
            elif f5 <= 0.88:
                cons.append(f"Home recent form weak ({f5:.2f})")
                nudge -= 0.012
        if h_mv and a_mv and h_mv > 0 and a_mv > 0 and h_mv / a_mv >= 3.0:
            pros.append(f"Usual XI quality edge (€{h_mv:.0f}M vs €{a_mv:.0f}M)")
            nudge += 0.010
        if h_ul.get("avg_minutes") is not None and float(h_ul["avg_minutes"]) < 220.0:
            cons.append(f"Home usual XI rotated/unsettled (avg {h_ul['avg_minutes']:.0f}' / 450')")
            nudge -= 0.010
        if h_st.get("pos_home") and a_st.get("pos_away"):
            if h_st["pos_home"] <= a_st["pos_away"] - 4:
                pros.append(f"Venue edge: Home #{h_st['pos_home']} at home vs Away #{a_st['pos_away']} away")
                nudge += 0.01
            elif h_st["pos_home"] >= a_st["pos_away"] + 6:
                cons.append(f"Venue table gap against Home (#{h_st['pos_home']} vs #{a_st['pos_away']})")
                nudge -= 0.01
        if h2h.get("total", 0) >= 3 and h2h["home_wins"] >= h2h["away_wins"] + 2:
            pros.append(f"H2H favors Home ({h2h['home_wins']}W-{h2h['draws']}D-{h2h['away_wins']}L)")

    elif is_away:
        if miss.get("away"):
            names = ", ".join(m["name"] for m in miss["away"][:2])
            cons.append(f"Confirmed XI alert: Away missing {names}")
            nudge -= 0.015
        if a.get("form_5") is not None:
            f5 = float(a["form_5"])
            if f5 >= 1.10:
                pros.append(f"Away recent form strong ({f5:.2f})")
                nudge += 0.012
            elif f5 <= 0.88:
                cons.append(f"Away recent form weak ({f5:.2f})")
                nudge -= 0.012
        if h_mv and a_mv and h_mv > 0 and a_mv > 0 and a_mv / h_mv >= 3.0:
            pros.append(f"Usual XI quality edge (€{a_mv:.0f}M vs €{h_mv:.0f}M)")
            nudge += 0.010
        if a_ul.get("avg_minutes") is not None and float(a_ul["avg_minutes"]) < 220.0:
            cons.append(f"Away usual XI rotated/unsettled (avg {a_ul['avg_minutes']:.0f}' / 450')")
            nudge -= 0.010
        if a_st.get("pos_away") and h_st.get("pos_home"):
            if a_st["pos_away"] <= h_st["pos_home"] - 4:
                pros.append(f"Venue edge: Away #{a_st['pos_away']} away vs Home #{h_st['pos_home']} at home")
                nudge += 0.01
            elif a_st["pos_away"] >= h_st["pos_home"] + 6:
                cons.append(f"Venue table gap against Away (#{a_st['pos_away']} vs #{h_st['pos_home']})")
                nudge -= 0.01
        if h2h.get("total", 0) >= 3 and h2h["away_wins"] >= h2h["home_wins"] + 2:
            pros.append(f"H2H favors Away ({h2h['away_wins']}W-{h2h['draws']}D-{h2h['home_wins']}L)")

    if not is_bb and (is_over or is_under):
        o25_vals = [x for x in (h.get("o25_rate"), a.get("o25_rate")) if x is not None]
        btts_vals = [x for x in (h.get("btts_rate"), a.get("btts_rate")) if x is not None]
        avg_o25 = sum(o25_vals) / len(o25_vals) if o25_vals else None
        avg_btts = sum(btts_vals) / len(btts_vals) if btts_vals else None

        if is_over:
            if stat_fit and mkt_fit and stat_fit["total_xg"] >= mkt_fit["total_xg"] + 0.25:
                pros.append(f"Stats xG ({stat_fit['total_xg']:.2f}) higher than market ({mkt_fit['total_xg']:.2f})")
            elif stat_fit and stat_fit["total_xg"] <= 2.15 and "over 2.5" in low:
                cons.append(f"Low stats xG ({stat_fit['total_xg']:.2f}) warns against Over 2.5")
            if "btts" in low and avg_btts is not None:
                if avg_btts >= 0.65:
                    pros.append(f"Both teams active in BTTS ({avg_btts * 100:.0f}% recent)")
                    nudge += 0.01
                elif avg_btts <= 0.35:
                    cons.append(f"Low recent BTTS rate ({avg_btts * 100:.0f}%)")
                    nudge -= 0.01
            elif avg_o25 is not None:
                if avg_o25 >= 0.65:
                    pros.append(f"High-scoring trend ({avg_o25 * 100:.0f}% Over 2.5 recently)")
                    nudge += 0.01
                elif avg_o25 <= 0.30:
                    cons.append(f"Low-scoring trend ({avg_o25 * 100:.0f}% Over 2.5 recently)")
                    nudge -= 0.01
            if (h2h.get("total") or 0) >= 3 and h2h_rates.get("avg_goals") is not None:
                if h2h_rates["avg_goals"] >= 3.0:
                    pros.append(f"Open H2H history ({h2h_rates['avg_goals']:.1f} avg goals)")
                elif h2h_rates["avg_goals"] <= 1.8:
                    cons.append(f"Tight H2H history ({h2h_rates['avg_goals']:.1f} avg goals)")
        elif is_under:
            if stat_fit and mkt_fit and stat_fit["total_xg"] <= mkt_fit["total_xg"] - 0.25:
                pros.append(f"Stats xG ({stat_fit['total_xg']:.2f}) tighter than market ({mkt_fit['total_xg']:.2f})")
            elif stat_fit and stat_fit["total_xg"] >= 3.15:
                cons.append(f"High stats xG ({stat_fit['total_xg']:.2f}) threatens Under")
            if avg_o25 is not None:
                if avg_o25 <= 0.35:
                    pros.append(f"Low-scoring trend ({avg_o25 * 100:.0f}% Over 2.5)")
                    nudge += 0.01
                elif avg_o25 >= 0.75:
                    cons.append(f"High-scoring trend ({avg_o25 * 100:.0f}% Over 2.5)")
                    nudge -= 0.01

    return pros, cons, _clamp(nudge, -0.025, 0.025)


def reason_pick(
    label: str,
    pick: dict[str, Any],
    match_ctx: dict[str, Any],
    steam_pct: float | None = None,
    cal_edge: float | None = None,
    consensus_n: int = 0,
    odds_age_hours: float | None = None,
) -> dict[str, Any]:
    """Combine math + SportyBet stats + market signals into a reasoned verdict for one pick."""
    odds = float(pick.get("odds") or 0.0)
    posted_p = float(pick.get("prob") or 0.0)
    push_p = float(pick.get("push_prob") or 0.0)
    ret = float(pick.get("ret") if pick.get("ret") is not None else odds * posted_p + push_p)
    margin_pct = (1.0 - ret) * 100.0
    floor = min(0.005, posted_p) if posted_p > 0 else 0.005      # a 0.07% long shot must not be lifted to 0.5%
    is_bb = bool(match_ctx.get("is_bb"))

    mkt_fit = match_ctx.get("mkt_fit")
    stat_fit = match_ctx.get("stat_fit")
    reasoned_fit = match_ctx.get("reasoned_fit")
    devig = match_ctx.get("devig") or {}
    evidence = float(match_ctx.get("evidence_depth") or 0.0)
    low_pick_lbl = (label or "").lower()
    c_fam = "corners" if (not is_bb and "corner" in low_pick_lbl) else ("bookings" if (not is_bb and "booking" in low_pick_lbl) else None)
    cnt_bundle = match_ctx.get(f"{c_fam}_fit") if c_fam else None
    if cnt_bundle:
        evidence = float(cnt_bundle.get("evidence") or evidence)

    # 1. De-vigged market probability (strips SportyBet's padding)
    if cnt_bundle:
        mkt_model_p = poisson.count_market_prob(cnt_bundle.get("mkt"), label)
    else:
        mkt_model_p = (
            basketball_model.predict_label(mkt_fit, label) if (is_bb and mkt_fit)
            else (poisson.model_prob(mkt_fit, label) if (not is_bb and mkt_fit) else None)
        )
    # A two-parameter model that lands 10+ points from SportyBet's own chance has misread the market (a half-time
    # combo read as full time, say). Don't let it manufacture a trap or an edge.
    model_off = mkt_model_p is not None and posted_p > 0 and (
        abs(mkt_model_p - posted_p) > 0.10
        or (abs(mkt_model_p - posted_p) > 0.03 and max(mkt_model_p, posted_p) / max(1e-9, min(mkt_model_p, posted_p)) > 1.6))
    if model_off:
        mkt_model_p = None
    if label in devig:
        mkt_p = devig[label]
    elif mkt_model_p is not None:
        mkt_p = mkt_model_p
    else:
        mkt_p = posted_p

    # A long shot must never be lifted above its own de-vigged price: with the posted chance at 0.6% and the
    # de-vigged one at 0.13%, a 0.5% floor made a 135.0 price look like +67% value.
    floor = min(floor, mkt_p) if mkt_p > 0 else floor

    # 2. Independent stats probability (when Sportradar or DC stats exist)
    if cnt_bundle:
        stat_p = poisson.count_market_prob(cnt_bundle.get("stat"), label)
    else:
        stat_p = (
            basketball_model.predict_label(stat_fit, label) if (is_bb and stat_fit)
            else (poisson.model_prob(stat_fit, label) if (not is_bb and stat_fit) else None)
        )

    # 3. Synthesized reasoned probability
    pros: list[str] = []
    cons: list[str] = []
    for ln in match_ctx.get("lineup_notes") or ():
        cons.append(ln)
    stat_pros, stat_cons, stat_nudge = _stat_alignment_notes(
        label, match_ctx.get("sr_ctx") or {}, stat_fit, mkt_fit, is_bb=is_bb, pick=pick
    )
    pros.extend(stat_pros)
    cons.extend(stat_cons)

    if cnt_bundle:
        raw_reasoned_p = poisson.count_market_prob(cnt_bundle.get("reasoned"), label)
    else:
        raw_reasoned_p = (
            basketball_model.predict_label(reasoned_fit, label) if (is_bb and reasoned_fit)
            else (poisson.model_prob(reasoned_fit, label) if (not is_bb and reasoned_fit) else None)
        )
    trust = 1.0
    if model_off:
        raw_reasoned_p = None
    if raw_reasoned_p is not None and 0.001 <= raw_reasoned_p <= 0.999:
        # A model fitted only to SportyBet's own prices knows nothing the prices don't, so where it disagrees with
        # the de-vigged price that is misfit, not an edge (on one real game it produced 'edges' of up to +128%).
        # Trust the model only as far as independent evidence (team stats, lineups) backs it.
        trust = 0.15 + 0.85 * _clamp(evidence / 0.6, 0.0, 1.0)
        # Only what the stats MOVED the model by counts: the model's own misfit against the de-vigged price (up to
        # 2.7 points on one real game) is not evidence, so the model is compared with itself before the stats.
        stat_move = raw_reasoned_p - (mkt_model_p if mkt_model_p is not None else mkt_p)
        reasoned_p = _clamp(mkt_p + trust * stat_move, floor, 0.995)
    else:
        # Non-goal / unmodeled lines: start from de-vigged prob + small bounded stat alignment
        reasoned_p = _clamp(mkt_p + stat_nudge * 0.5, floor, 0.995)

    # Guard against Poisson/Gaussian tail distortion on extreme handicap lines & blowout underdog traps
    dom = match_ctx.get("dominance") or {}
    fav_side = dom.get("fav_side")
    is_heavy_fav = bool(dom.get("is_heavy_fav"))
    hcp_side, hcp_line = _parse_handicap_side_and_line(label, is_bb=is_bb)
    blowout_trap = False
    deep_blowout_veto = False
    winning_bias = 0.0

    if not is_bb and hcp_side and hcp_line is not None:
        # Extreme lines (|line| >= 2.5): shrink strongly toward de-vigged market so Poisson tails don't invent fake EV
        if abs(hcp_line) >= 2.5:
            reasoned_p = _clamp(0.75 * mkt_p + 0.25 * reasoned_p, floor, 0.995)
        # Backing the underdog with a big positive handicap (+2.0 to +5.0+) against a heavy/high-scoring favorite
        if fav_side and hcp_side != fav_side and hcp_line >= 2.0 and is_heavy_fav:
            blowout_trap = True
            opp_xg = dom.get("fav_xg") or 2.2
            cons.append(f"Blowout risk: backing underdog +{hcp_line:g} against high-scoring favorite ({opp_xg:.2f} xG)")
            # Overdispersion tail dampening: never claim positive EV on passive underdog deep handicaps
            reasoned_p = min(reasoned_p, max(floor, mkt_p * 0.96))
            if hcp_line >= 2.5 or (dom.get("fav_prob") or 0) >= 0.74 or opp_xg >= 2.4:
                deep_blowout_veto = True

    elif is_bb and hcp_side and hcp_line is not None:
        if abs(hcp_line) >= 12.5:
            reasoned_p = _clamp(0.75 * mkt_p + 0.25 * reasoned_p, floor, 0.995)
        if fav_side and hcp_side != fav_side and hcp_line >= 10.5 and is_heavy_fav:
            blowout_trap = True
            fav_diff = dom.get("fav_diff") or 9.0
            cons.append(f"Blowout risk: backing underdog +{hcp_line:g} against heavy favorite (-{fav_diff:.1f} projected margin)")
            reasoned_p = min(reasoned_p, max(floor, mkt_p * 0.96))
            if hcp_line >= 12.5 or (dom.get("fav_prob") or 0) >= 0.78 or fav_diff >= 11.5:
                deep_blowout_veto = True

    # Good winning bias: reward proven dominant favorites
    if not is_bb and fav_side and is_heavy_fav:
        low_lbl = (label or "").lower()
        fav_prefix = "home" if fav_side == "home" else "away"
        opp_prefix = "away" if fav_side == "home" else "home"
        side = pick_lean(label, pick)[0]
        result_market = low_lbl.startswith(("1x2:", "double chance:", "draw no bet:"))
        backs_fav_win = result_market and side == fav_prefix
        backs_fav_goals = low_lbl.startswith(f"{fav_prefix} total: over")
        backs_fav_hcp = (hcp_side == fav_side and hcp_line is not None and hcp_line <= -0.5)
        backs_match_over = low_lbl.startswith("total: over")
        has_attack_stats = (
            (dom.get("fav_gf") is not None and float(dom["fav_gf"]) >= 1.8)
            or (dom.get("fav_xg") is not None and float(dom["fav_xg"]) >= 2.1)
        )
        if has_attack_stats and (backs_fav_win or backs_fav_goals or backs_fav_hcp or backs_match_over):
            # Never apply positive bias to extreme negative handicaps like -4.5 unless odds/market already support
            if backs_fav_hcp and hcp_line is not None and hcp_line <= -3.5:
                winning_bias += 0.01
            else:
                winning_bias += 0.028
                if dom.get("fav_form5") is not None and float(dom["fav_form5"]) >= 1.10:
                    winning_bias += 0.012
                if dom.get("dog_ga") is not None and float(dom["dog_ga"]) >= 1.4:
                    winning_bias += 0.010
                if not any("attacking favorite" in p.lower() for p in pros):
                    pros.append(f"Dominant attacker edge ({dom.get('fav_xg') or 0:.2f} xG)")
        elif (result_market and side == opp_prefix) or low_lbl.startswith(f"{opp_prefix} total: over"):
            winning_bias -= 0.015
    elif is_bb and fav_side and is_heavy_fav:
        low_lbl = (label or "").lower()
        fav_prefix = "home" if fav_side == "home" else "away"
        opp_prefix = "away" if fav_side == "home" else "home"
        backs_fav_win = low_lbl.startswith((f"winner (incl. ot): {fav_prefix}", f"winner: {fav_prefix}", f"1h winner: {fav_prefix}", f"draw no bet: {fav_prefix}"))
        backs_fav_spread = (hcp_side == fav_side and hcp_line is not None and -10.5 <= hcp_line <= -1.5)
        if backs_fav_win or backs_fav_spread:
            winning_bias += 0.020
            if dom.get("fav_form5") is not None and float(dom["fav_form5"]) >= 1.10:
                winning_bias += 0.010
            pros.append(f"Dominant basketball favorite ({(dom.get('fav_prob') or 0) * 100:.0f}% implied)")
        elif low_lbl.startswith((f"winner (incl. ot): {opp_prefix}", f"winner: {opp_prefix}")):
            winning_bias -= 0.015

    # Guard against unmodeled extreme divergence when stats are weak (Section 02/03: don't size up on outliers)
    large_disagreement = False
    if mkt_p > 0 and not blowout_trap:
        gap_vs_mkt = reasoned_p - mkt_p
        if gap_vs_mkt > 0.10:
            reasoned_p = _clamp(mkt_p + 0.10 + 0.35 * (gap_vs_mkt - 0.10), floor, 0.995)
            gap_vs_mkt = reasoned_p - mkt_p
        elif gap_vs_mkt < -0.10:
            # the same cap downwards: the stats cannot overturn the market in either direction
            reasoned_p = _clamp(mkt_p - 0.10 + 0.35 * (gap_vs_mkt + 0.10), floor, 0.995)
            gap_vs_mkt = reasoned_p - mkt_p
        if stat_p is not None and gap_vs_mkt > 0.12:
            large_disagreement = True
            cons.append(f"Large gap vs market ({gap_vs_mkt * 100:+.1f}%) — recheck model before sizing up")

    # Apply mild settled calibration feedback (half-weight bounded)
    if cal_edge is not None:
        if cal_edge >= 0.015:
            pros.append(f"Positive settled track record ({cal_edge * 100:+.1f}%)")
        elif cal_edge <= -0.02:
            cons.append(f"Weak settled track record ({cal_edge * 100:+.1f}%)")
        reasoned_p = _clamp(reasoned_p + _clamp(cal_edge * 0.35, -0.03, 0.03), floor, 0.995)

    reasoned_p = round(reasoned_p, 5)
    reasoned_ev = (reasoned_p * odds + push_p - 1.0) if odds > 1.0 else -1.0
    fair_odds = round((1.0 - push_p) / max(1e-5, reasoned_p), 2) if reasoned_p > 0 else None
    model_vs_posted = round(reasoned_p - posted_p, 4)

    # Model estimation error band (Section 03): shrinks with independent evidence & tight model fit
    fit_err = float((mkt_fit or {}).get("fit_err") or 0.0)
    est_error = round(
        (0.045 - 0.027 * _clamp(evidence, 0.0, 1.0)) + min(0.015, 0.5 * math.sqrt(max(0.0, fit_err))),
        5,
    )
    breakeven_p = ((1.0 - push_p) / odds) if odds > 1.0 else 1.0
    prob_gap = round(reasoned_p - breakeven_p, 5)
    clears_error = bool(prob_gap > est_error and reasoned_ev > 0.0)

    # 4. Market microstructure signals (margin, Poisson padding, steam, consensus, staleness)
    if mkt_model_p is not None:
        pad_diff = mkt_model_p - posted_p
        if pad_diff >= 0.02:
            pros.append(f"Implied model +{pad_diff * 100:.1f}% vs SportyBet posted prob")
        elif pad_diff <= -0.04:
            cons.append(f"Pricing trap: implied model is {pad_diff * 100:.1f}% below posted")

    if margin_pct <= 4.5:
        pros.append(f"Low house margin ({margin_pct:.1f}%)")
    elif margin_pct >= 9.0:
        cons.append(f"High house margin ({margin_pct:.1f}%)")

    if steam_pct is not None:
        if steam_pct <= -2.0:
            pros.append(f"Sharp steam shortening ({steam_pct:+.1f}%)")
        elif steam_pct >= 4.0:
            cons.append(f"Anti-steam drift ({steam_pct:+.1f}%) — market moving away")

    if consensus_n >= 2:
        pros.append(f"Backed in {consensus_n} Code Hub / saved slips")

    is_stale = bool(odds_age_hours is not None and odds_age_hours > 24.0)
    if is_stale:
        cons.append(f"Stale odds ({odds_age_hours:.0f}h old — refresh before betting)")

    # 5. Confidence (0..100) & Verdict
    conf = 45.0
    conf += 22.0 * evidence
    if mkt_fit is not None:
        conf += 10.0
    if margin_pct <= 5.0:
        conf += 8.0
    elif margin_pct >= 9.0:
        conf -= 12.0
    if steam_pct is not None and steam_pct <= -2.0:
        conf += 7.0
    if steam_pct is not None and steam_pct >= 4.0:
        conf -= 20.0
    if len(pros) >= 2 and not cons:
        conf += 8.0
    conf -= 10.0 * len(cons)
    confidence = int(round(_clamp(conf, 5.0, 98.0)))

    severe_trap = (
        deep_blowout_veto
        or (mkt_model_p is not None and (mkt_model_p - posted_p) <= -0.05)
        or (steam_pct is not None and steam_pct >= 4.0)
        or (reasoned_ev <= -0.08 and margin_pct >= 9.0)
    )
    if severe_trap:
        verdict = "AVOID"
    elif blowout_trap or is_stale or reasoned_ev < -0.04 or margin_pct >= 9.0 or (len(cons) >= 2 and len(cons) > len(pros)):
        verdict = "CAUTION"
    elif reasoned_ev >= 0.015 and clears_error and confidence >= 55 and not cons and evidence >= 0.15:
        verdict = "STRONG"           # a value claim needs independent evidence & must clear estimation error
    elif reasoned_ev >= -0.015 and confidence >= 45:
        verdict = "GOOD"
    else:
        verdict = "NEUTRAL"

    # Defensible Quarter-Kelly stake (Section 03 / 10 / 11): zero unless edge clears error with independent evidence
    if (
        verdict not in ("AVOID", "CAUTION")
        and evidence >= 0.15
        and clears_error
        and odds > 1.0
    ):
        kelly_q25 = _devig.kelly_fraction(reasoned_p, odds, push_prob=push_p, fraction=0.25, max_kelly=0.05)
        if large_disagreement:
            kelly_q25 *= 0.5
    else:
        kelly_q25 = 0.0
    n_required = _devig.sample_size_check(edge=reasoned_ev, prob=reasoned_p, odds=odds, push_prob=push_p)["n_required"] if reasoned_ev > 0.001 else None

    # Odds-neutral ranking score: driven by EV, house return, confidence, evidence & smart attacking bias
    score = (
        reasoned_ev * 2.2
        + (ret - 0.90) * 1.2
        + (confidence / 100.0) * 0.12
        + 0.03 * evidence
        + winning_bias
        + (0.03 if (steam_pct is not None and steam_pct <= -2.0) else 0.0)
        - (0.18 if verdict == "AVOID" else 0.06 if verdict == "CAUTION" else 0.0)
    )

    return {
        "label": label,
        "odds": odds,
        "posted_prob": posted_p,
        "mkt_prob": round(mkt_p, 5),
        "stat_prob": round(stat_p, 5) if stat_p is not None else None,
        "reasoned_prob": reasoned_p,
        "basis": "prices and stats" if evidence >= 0.15 else "prices only",
        "trace": {"posted": round(posted_p, 5), "devigged": round(mkt_p, 5),
                  "model": round(raw_reasoned_p, 5) if raw_reasoned_p is not None else None,
                  "trust": round(trust, 3), "est_error": est_error, "final": reasoned_p},
        "fair_odds": fair_odds,
        "reasoned_ev": round(reasoned_ev, 5),
        "ev_pct": round(reasoned_ev * 100.0, 2),
        "prob_gap": prob_gap,
        "est_error": est_error,
        "clears_error": clears_error,
        "kelly_frac": round(kelly_q25, 5),
        "n_required": n_required,
        "model_vs_posted": model_vs_posted,
        "margin_pct": round(margin_pct, 2),
        "confidence": confidence,
        "verdict": verdict,
        "pros": pros,
        "cons": cons,
        "reasons": pros + cons,
        "reasoned_score": round(score, 4),
    }


def _mask_obj(label: str, v: dict[str, Any]) -> dict[str, Any] | None:
    """Return a dict with win/push masks for markets.relation(), computing lazily if from DB picks."""
    if "win" in v:
        return v
    if v.get("sport") == "basketball":
        return None
    mid = v.get("mid")
    if not mid:
        return None
    odesc = v.get("odesc") or (label.split(": ", 1)[1] if ": " in label else label)
    return markets.leg_info(mid, v.get("spec") or "", odesc)


def find_better_alternative(
    label: str,
    priced: dict[str, dict[str, Any]],
    reasoned_by_label: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Find a same-match alternative that offers either:
    - Safer coverage (`markets.covers(alt, base)`) with better reasoned EV, OR
    - Better odds (`odds >= base.odds * 1.05`) with strong/good reasoned EV and non-conflicting thesis.
    """
    base = priced.get(label)
    base_r = reasoned_by_label.get(label)
    if not base or not base_r or base.get("cond"):
        return None
    base_m = _mask_obj(label, base)
    if base_m is None:
        return None

    best_safer = None
    best_upgrade = None
    base_ev = base_r["reasoned_ev"]
    base_odds = base["odds"]

    for alt_lbl, alt in priced.items():
        if alt_lbl == label or alt.get("cond"):
            continue
        alt_r = reasoned_by_label.get(alt_lbl)
        if not alt_r or alt_r["verdict"] in ("AVOID", "CAUTION"):
            continue
        alt_m = _mask_obj(alt_lbl, alt)
        if alt_m is None:
            continue

        rel = markets.relation(alt_m, base_m)
        if rel == "conflict":
            continue

        # 1. Safer pick that wins whenever base wins (or pushes) and has better EV
        if rel in ("a_covers_b", "same") and alt_r["reasoned_ev"] >= base_ev + 0.008 and alt["odds"] >= 1.10:
            if best_safer is None or (alt_r["reasoned_ev"], alt_r["reasoned_prob"]) > (best_safer["reasoned_ev"], best_safer["reasoned_prob"]):
                best_safer = {
                    "kind": "Safer Value",
                    "label": alt_lbl,
                    "odds": alt["odds"],
                    "reasoned_prob": alt_r["reasoned_prob"],
                    "reasoned_ev": alt_r["reasoned_ev"],
                    "ev_pct": alt_r["ev_pct"],
                    "verdict": alt_r["verdict"],
                    "sel": {"marketId": alt.get("mid"), "specifier": alt.get("spec") or "", "outcomeId": alt.get("oid")},
                    "why": f"Covers this pick with {alt_r['ev_pct']:+.1f}% EV vs {base_r['ev_pct']:+.1f}%",
                }

        # 2. Higher-odds upgrade (same family & compatible thesis, better odds & stronger EV)
        is_compatible = rel in ("b_covers_a", "overlap")
        if (
            is_compatible
            and alt["odds"] >= base_odds * 1.05
            and alt["odds"] <= 6.5
            and alt_r["reasoned_prob"] >= 0.35
            and alt_r["reasoned_ev"] >= max(0.0, base_ev + 0.005)
        ):
            if best_upgrade is None or (alt_r["reasoned_ev"], alt["odds"]) > (best_upgrade["reasoned_ev"], best_upgrade["odds"]):
                best_upgrade = {
                    "kind": "Better Odds",
                    "label": alt_lbl,
                    "odds": alt["odds"],
                    "reasoned_prob": alt_r["reasoned_prob"],
                    "reasoned_ev": alt_r["reasoned_ev"],
                    "ev_pct": alt_r["ev_pct"],
                    "verdict": alt_r["verdict"],
                    "sel": {"marketId": alt.get("mid"), "specifier": alt.get("spec") or "", "outcomeId": alt.get("oid")},
                    "why": f"{alt['odds']:.2f} vs {base_odds:.2f} with {alt_r['ev_pct']:+.1f}% EV ({alt_r['reasoned_prob'] * 100:.0f}% est.)",
                }

    # If the base pick itself is weak/avoid, prefer safer value or upgrade; otherwise prefer upgrade if EV is positive
    if base_r["verdict"] in ("AVOID", "CAUTION"):
        return best_safer or best_upgrade
    return best_upgrade or best_safer


def reason_match(
    priced: dict[str, dict[str, Any]],
    sr_ctx: dict | None = None,
    start_ms: int | None = None,
    sport_id: str = "sr:sport:1",
    steam_map: dict[str, float] | None = None,
    cal_adj: dict[str, float] | None = None,
    consensus_map: dict[str, int] | None = None,
    odds_age_hours: float | None = None,
    dc_fit: dict | None = None,
    event_id: str | None = None,
    tournament: str | None = None,
    lineup_ctx: dict | None = None,
) -> dict[str, Any]:
    """Run full SportyBet-native reasoning across all modeled picks of one match."""
    match_ctx = synthesize_match_model(
        priced, sr_ctx=sr_ctx, start_ms=start_ms, sport_id=sport_id,
        dc_fit=dc_fit, tournament=tournament, lineup_ctx=lineup_ctx,
    )
    steam_map = steam_map or {}
    cal_adj = cal_adj or {}
    consensus_map = consensus_map or {}

    reasoned: dict[str, dict[str, Any]] = {}
    for lbl, v in priced.items():
        if v.get("cond"):
            continue
        mkt_part = lbl.split(":", 1)[0] if ":" in lbl else lbl
        cal_edge = cal_adj.get(calibrate._market_family(mkt_part)) if cal_adj else None
        r = reason_pick(
            lbl, v, match_ctx,
            steam_pct=steam_map.get(lbl),
            cal_edge=cal_edge,
            consensus_n=consensus_map.get(lbl, 0),
            odds_age_hours=odds_age_hours,
        )
        if event_id:
            r["sel"] = {
                "eventId": event_id,
                "marketId": v.get("mid"),
                "specifier": v.get("spec") or "",
                "outcomeId": v.get("oid"),
            }
        reasoned[lbl] = r

    # Attach better-odds alternatives to each reasoned pick
    for lbl, r in reasoned.items():
        r["better_alt"] = find_better_alternative(lbl, priced, reasoned)

    ranked = sorted(
        (r for r in reasoned.values() if r["verdict"] != "AVOID"),
        key=lambda r: (-r["reasoned_score"], -r["reasoned_ev"]),
    )
    eligible = [r for r in ranked if r["odds"] >= 1.20 and r["reasoned_prob"] >= 0.30] or ranked
    top_value = interleave_by_zone(eligible, limit=4)
    top_upgrades = [
        r for r in ranked
        if 1.55 <= r["odds"] <= 5.0 and r["verdict"] in ("STRONG", "GOOD") and r["reasoned_ev"] > 0
    ][:3]

    return {
        "ctx": match_ctx,
        "by_label": reasoned,
        "top_picks": top_value,
        "top_upgrades": top_upgrades,
        "inversions": match_ctx["inversions"][:5],
    }


def _game_identity(row: dict[str, Any]) -> tuple[str, str, int | None] | None:
    """Normalized (home, away, start_ms) tuple to catch mirrored event records."""
    home = (row.get("home") or "").strip().lower()
    away = (row.get("away") or "").strip().lower()
    if not (home and away) and row.get("match") and " v " in row["match"]:
        home, away = (p.strip().lower() for p in row["match"].split(" v ", 1))
    if not (home and away):
        return None
    return (home, away, row.get("start_ms"))


def dedupe_by_game(
    rows: list[dict[str, Any]],
    seen_ids: set[str] | None = None,
    seen_matches: set[tuple[str, str, int | None]] | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Keep at most one (first / highest-ranked) row per event_id and normalized (home, away, start_ms)."""
    s_ids = set(seen_ids) if seen_ids else set()
    s_matches = set(seen_matches) if seen_matches else set()
    out: list[dict[str, Any]] = []
    for r in rows:
        eid = r.get("event_id")
        ident = _game_identity(r)
        if eid and eid in s_ids:
            continue
        if ident and ident in s_matches:
            continue
        if eid:
            s_ids.add(eid)
        if ident:
            s_matches.add(ident)
        out.append(r)
        if limit is not None and len(out) >= limit:
            break
    return out


def interleave_by_zone(
    rows: list[dict[str, Any]],
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Round-robin rows across odds zones (low / medium / high / vlow) preserving within-zone rank,
    so recommendations don't cluster exclusively in a single narrow odds band."""
    if not rows:
        return []
    buckets: dict[str, list[dict[str, Any]]] = {}
    zone_order: list[str] = []
    for r in rows:
        z = r.get("zone") or picks.zone(float(r.get("odds") or 1.0))
        if z not in buckets:
            buckets[z] = []
            zone_order.append(z)
        buckets[z].append(r)

    out: list[dict[str, Any]] = []
    idx = 0
    while len(out) < (limit if limit is not None else len(rows)):
        added = False
        for z in zone_order:
            b = buckets[z]
            if idx < len(b):
                out.append(b[idx])
                added = True
                if limit is not None and len(out) >= limit:
                    break
        if not added:
            break
        idx += 1
    return out
