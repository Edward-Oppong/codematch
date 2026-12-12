# CodeMatch · Quantitative Sports Odds Analytics & Accumulator Optimization Platform

<p align="center">
  <img src="docs/images/codematch-hero.jpg" alt="CodeMatch Portfolio Hero" width="100%" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/CodeMatch-v6.0-1f6b4a?style=for-the-badge" alt="CodeMatch v6.0" />
  <img src="https://img.shields.io/badge/Python%20%7C%20Flask%20%7C%20NumPy-16211c?style=for-the-badge" alt="Stack" />
  <img src="https://img.shields.io/badge/Pytest-41%20Files%20%7C%20229%20Tests-276c44?style=for-the-badge" alt="Tests" />
</p>

> **One-Line Summary:** A full-stack quantitative sports-odds analytics platform built in Python, Flask, SQLite, and NumPy to audit bookmaker booking codes, synthesize live odds + Sportradar statistics via a reasoning engine, cure Grade F accumulators into Grade B/A slips, and surface balanced +EV singles without single-odds bias.

---

## CV / Resume Bullets

- **Designed and developed a full-stack quantitative analytics platform** (`v6.0`) for football & basketball bookmaker odds analysis, SportyBet-native reasoning, accumulator curing, and constrained selection optimization using Python 3.12, Flask, SQLite (WAL mode), and NumPy.
- **Built a SportyBet-native Reasoning & Better-Odds Engine** (`reasoning.py`) combining de-vigged Poisson/Gaussian anchors, enriched Sportradar form/goals/O2.5%/BTTS%/H2H/venue standings (`features.py`), line steam, and calibration into `fair_odds`, `reasoned_ev`, trap verdicts, and bitmask-verified `Safer Value` / `Better Odds` swaps (`find_better_alternative`).
- **Eliminated short-odds bias & duplicate match recommendations** (`dedupe_by_game`, `interleave_by_zone`) by evaluating all eligible markets per match *before* selecting 1 pick per fixture, using odds-neutral EV scoring and balanced interleaving across odds zones.
- **Engineered a Grade-Upgrading Code Surgeon** (`cure_code` in `codes.py`) that transforms Grade F/D/C slips into Grade B/A slips via return-preserving market swaps and compounded house-drag trimming.
- **Automated live Sportradar GISMO stats ingestion** via Bookmarklet Bridge `v6` (`bridge.py`, `snippets.py`), auto-queuing `stats_match_stats`, `stats_team_lastx`, `stats_versus_recent`, and `season_livetable` for both single-game and league fetches with server-side short-lived token sharing.
- **Implemented probability and bookmaker-margin calculations**, outcome-based market logic (`markets.py`, `alternatives.py`), combinatorial target-odds knapsack optimization (`target.py`), Dixon–Coles/Elo & Basketball models (`dc_model.py`, `elo.py`, `bb_rating.py`, `bb_elo.py`), walk-forward backtesting (`backtest.py`, `bb_backtest.py`), Quarter-Kelly sizing, CLV tracking, and an automated `pytest` suite (**41 test modules, 229 tests**).

---

<p align="center">
  <img src="docs/images/reasoning-architecture.jpg" alt="CodeMatch v6.0 Reasoning and Code Surgeon Architecture" width="100%" />
</p>

---

## Quantitative & Mathematical Foundations

### 1. Compounded House Margin (Accumulator Drag)
Bookmakers apply an overround $m$ to each market. In an accumulator of $N$ legs, the true expected return diminishes exponentially:
$$E[R_{\text{parlay}}] = \prod_{i=1}^{N} (1 - m_i)$$
A standard 10-leg accumulator with an 8% margin per leg retains only:
$$(1 - 0.08)^{10} = 0.92^{10} \approx 43.4\% \implies \mathbf{56.6\% \text{ loss to house margin}}$$
CodeMatch calculates this exact drag and ranks slips by expected return ($E[R]$) rather than misleading nominal odds.

### 2. Target Odds Optimization (Knapsack Variant)
Given a match pool $\mathcal{M}$ and candidate market selections $\mathcal{C}_j$ for each match, the engine solves:
$$\max \prod_{j \in \mathcal{S}} P(c_j) \quad \text{subject to} \quad \prod_{j \in \mathcal{S}} \text{Odds}(c_j) \ge T, \quad |\mathcal{S} \cap \text{Match}_k| \le 1$$
Where $T$ is the target odds threshold. NumPy vectorization enables sub-10ms combinatorial search across thousands of permutations.

### 3. Quarter-Kelly Stake Sizing
To prevent Gambler's Ruin while capitalizing on positive edge ($b p - q > 0$):
$$f^* = 0.25 \times \frac{b \cdot p - (1 - p)}{b}$$
Where $b = \text{odds} - 1$, $p = \text{probability}$, and the 0.25 dampening factor restricts drawdown to acceptable risk tolerances.

### 4. Closing Line Value (CLV) & Price-Quality Evidence
$$\text{CLV} = \frac{\text{Odds}_{\text{placed}}}{\text{Odds}_{\text{closing}}} - 1$$
By archiving the odds movement timeline up to kickoff, CodeMatch provides quantitative **evidence of price quality** relative to closing market prices (combined with walk-forward Brier Skill Score and calibration tracking to evaluate true edge).

---

## System Architecture

```mermaid
flowchart TD
    subgraph Client ["Client Browser (SportyBet Environment)"]
        SB["SportyBet Live Session"]
        BM["CodeMatch Bookmarklet (Bridge)"]
        SB -->|DOM / JSON Payload| BM
    end

    subgraph Security ["Security & Verification Gate"]
        AUTH["Constant-time Token Check"]
        ORIGIN["Origin & DNS Rebinding Filter"]
        BM -->|Local Post with Secret Key| AUTH
        AUTH --> ORIGIN
    end

    subgraph Core ["CodeMatch Core Server (Flask & Python 3.12)"]
        API["Bridge & Ingestion Routes"]
        ORIGIN --> API
        PARSER["Market & Probability Parser"]
        API --> PARSER
        
        subgraph Engine ["Quantitative Analytics Engine"]
            PB["Custom Parlay Builder (Knapsack / Staggered / Barbell)"]
            SURG["Batch Code Surgeon & Toxicity Grader"]
            VAL["Value Singles Scanner (Quarter-Kelly)"]
            CLV["CLV Tracker & Wilson Calibration"]
        end
        
        PARSER --> Engine
        
        subgraph Storage ["High-Performance Storage"]
            DB[("SQLite 3 (WAL Mode, Memory Temp Store)")]
        end
        
        Engine <--> DB
    end

    subgraph UI ["User Interface (Jinja2 & Custom CSS System)"]
        DOCK["Sticky Floating Booking Dock"]
        STEPPER["4-Step Betting Pipeline"]
        DISPATCH["1-Click Code Dispatcher"]
        Engine --> UI
        DISPATCH -.->|Queue Booking Order| BM
    end
```

### Quantitative Analytics Execution Pipeline

```mermaid
flowchart LR
    RAW["Raw Bookmaker Odds\n(SportyBet Markets)"] --> DE_MARGIN["De-Margining Engine\n(Fair Probability Derivation)"]
    DE_MARGIN --> POOL["Multi-Market Candidate Pool\n(Filtered by min_prob & positive odds)"]
    POOL --> SOLVER["Combinatorial Knapsack Solver\n(Target Odds & Staggered Interval Scheduling)"]
    SOLVER --> SURGEON["Toxicity Auditor & Code Surgeon\n(compounded overround pruner)"]
    SURGEON --> SIZING["Quarter-Kelly Sizing Engine\n(Optimal Growth & Ruin Prevention)"]
    SIZING --> SETTLE["Post-Kickoff Settlement & CLV Engine\n(Empirical Edge & Wilson 95% CI)"]

    style RAW fill:#f2f4f1,stroke:#4a5650,color:#16211c
    style DE_MARGIN fill:#e2efe7,stroke:#1f6b4a,color:#16211c
    style POOL fill:#e2efe7,stroke:#1f6b4a,color:#16211c
    style SOLVER fill:#e2efe7,stroke:#1f6b4a,color:#16211c
    style SURGEON fill:#e4f1e8,stroke:#276c44,color:#16211c
    style SIZING fill:#e2efe7,stroke:#1f6b4a,color:#16211c
    style SETTLE fill:#e4f1e8,stroke:#1f6b4a,color:#16211c
```

---

## Design System & Semantic Color Tokens

CodeMatch pairs mathematical rigor with an institutional, distraction-free visual design system passing **WCAG AAA** standards:

<p align="center">
  <img src="docs/images/palette.svg" alt="CodeMatch Semantic Color System" width="100%" />
</p>

| Token / Grade | Light Hex | Dark Hex | Visual Role |
|---|---|---|---|
| **Pitch Green (`--accent`)** | `#1f6b4a` | `#6fcf9f` | Primary brand accent, positive expectation, winning indicators |
| **Chalk Canvas (`--paper`)** | `#f2f4f1` | `#121815` | Low-strain background canvas (light chalk / deep pitch dark) |
| **Surface Card (`--surface`)**| `#ffffff` | `#1a221e` | High-contrast data containers and table cards |
| **Grade A Toxicity** | `#276c44` | `#7ed3a0` | Ultra-low house drag ($<10\%$), sharp bettor standard |
| **Grade C Toxicity** | `#b57a1e` | `#e8b75c` | High drag warning ($20\% - 35\%$), actionable for Code Surgeon |
| **Grade F Toxicity** | `#a33a2b` | `#f29a8c` | Severe toxic drag ($>55\%$ cut), alerts bettor to irrational accumulator pricing |
| **Selection Highlight (`--sel`)**| `#f1e08a` | `#4a4220` | Restrained golden highlight for currently evaluated market row |

---

## Technical Highlights for Recruiters & Hiring Managers

| Category | Implementation Details |
|---|---|
| **Language & Frameworks** | Python 3.12, Flask, Werkzeug, NumPy |
| **Database Engineering** | SQLite3 configured with WAL mode (`PRAGMA journal_mode=WAL`), 30-second busy timeout, 256MB memory mapping (`mmap_size`), and indexed composite lookups (`picks(event_id, family)`). |
| **Algorithms** | Dynamic Programming knapsack solver, chronological interval scheduling, combinatorial permutation generating (C(N,k)), Wilson score confidence interval calculation, Elo rating system, Dixon-Coles Poisson model, Empirical-Bayes shrinkage, walk-forward backtesting. |
| **Frontend Architecture** | Zero npm dependencies, 100% vanilla CSS custom tokens, system dark mode support (`color-scheme: dark`), responsive fluid layout, floating action dock. |
| **Security Engineering** | Mitigated DNS rebinding, enforced strict Origin / Referer validation, constant-time authentication tokens, cross-site fetch refusal (`Sec-Fetch-Site`). |
| **DevOps & Cloud** | Ready for 1-click cloud deployment via `render.yaml`, multi-stage Docker containerization (`Dockerfile`), Windows batch launcher (`start.bat`), Unix shell script (`start.sh`). |
| **Testing & Reliability** | 229 automated tests across 41 test modules using `pytest`, covering market models, SportyBet reasoning, Grade F curing, bridge v6, independent prediction (Elo, Dixon-Coles, Basketball), value detection, backtesting, security, and UI routes. |

---

## Repository Structure Overview

```text
├── app/
│   ├── analysis/             # Quantitative algorithms (pure mathematical models)
│   │   ├── reasoning.py      # SportyBet-native reasoning, better-odds swaps, zone mix & dedupe
│   │   ├── parlay_builder.py # Target odds & round-robin parlay generation
│   │   ├── target.py         # Dynamic programming knapsack optimization
│   │   ├── codes.py          # Booking-code review & Grade F -> B/A cure_code
│   │   ├── settle.py         # Automatic scoreline & refund leg settlement
│   │   ├── alternatives.py   # Safer/riskier line substitution & pricing consistency check
│   │   ├── markets.py        # 4-coordinate scoreline outcome state engine
│   │   ├── features.py       # Leak-free feature store + Sportradar stats overlay
│   │   ├── elo.py            # Independent Elo ratings (home +65, goal-diff K-factor)
│   │   ├── dc_model.py       # Dixon-Coles model (time-decay, Empirical-Bayes, rest-day adj.)
│   │   ├── poisson.py        # Implied Dixon-Coles Poisson model from SportyBet odds
│   │   ├── basketball_model.py / bb_rating.py / bb_elo.py / bb_backtest.py
│   │   ├── value.py          # EV = p*O - 1 detection, market-prior shrinkage, Kelly caps
│   │   ├── acca.py           # Correlation-aware accumulator builder
│   │   └── backtest.py       # Walk-forward chronological backtester
│   ├── routes/               # Flask blueprints (codes, leagues, games, results, bridge, models, basketball)
│   ├── sources/              # SportyBet bridge v6, Sportradar GISMO, football-data.co.uk, ESPN, Basketball
│   ├── templates/            # Jinja2 templates & unified 4-step betting pipeline
│   ├── static/css/           # Design system (tokens, floating dock, responsive layout)
│   ├── config.py             # Host authorization, database paths, and upload limits
│   ├── db.py                 # SQLite schema migration and WAL performance configuration
│   └── store.py              # Repository pattern for entities and odds history
├── docs/images/              # Banners, architecture visuals, and SVG color/grade cards
├── tests/                    # 41 automated test modules (229 tests) covering all modules
├── Dockerfile                # Production multi-stage container build
├── render.yaml               # 1-click Render blueprint specification
├── start.bat / start.sh      # Zero-config local execution scripts
└── README.md                 # Primary project documentation
```