# CodeMatch · Quantitative Sports Odds Analytics & Accumulator Optimization Platform

> **Current flow, December 2026.** The source of truth is [ARCHITECTURE.md](ARCHITECTURE.md). Games are decided only once their team stats are in. Each game gets one decision (the program shortlists, Groq takes one option or leaves the game out, and a swap is applied, never offered as a second set of odds). Value Singles is the full market list, reached from Today. Parts of this document describe the earlier layout.

<p align="center">
  <img src="docs/images/codematch-hero.jpg" alt="CodeMatch Portfolio Hero" width="100%" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/CodeMatch-v7.0-184e45?style=for-the-badge" alt="CodeMatch v7.0" />
  <img src="https://img.shields.io/badge/Python%20%7C%20Flask%20%7C%20NumPy-161b1d?style=for-the-badge" alt="Stack" />
  <img src="https://img.shields.io/badge/Pytest-46%20Files%20%7C%20304%20Tests-184e45?style=for-the-badge" alt="Tests" />
</p>

> **One-Line Summary:** A full-stack quantitative sports-pricing workbench (`Quant Paper & Deep Slate v7.0`) built in Python, Flask, SQLite, and NumPy to strip bookmaker overrounds via Shin/Power normalization (`devig.py`), gate bets against model estimation error, size stakes with push-aware fractional Kelly, cure Grade F accumulators into Grade B/A slips, and audit price quality via pre-kickoff CLV and sample-size proofs.

---

## CV / Resume Bullets

- **Designed and engineered a full-stack quantitative sports-pricing workbench** (`v7.0`) for football & basketball market de-vigging, estimation-error gating, accumulator surgery, and constrained optimization using Python 3.12, Flask, SQLite (WAL mode), and NumPy.
- **Built a Market Normalization & Error-Gated Reasoning Engine (`devig.py`, `reasoning.py`, `value.py`)** combining **Shin**, **Power**, and **Proportional** de-vigged Poisson/Gaussian anchors with enriched Sportradar GISMO telemetry (`features.py`), >10pp divergence dampening, estimation-error clearance checks (`prob_gap > est_error`), `reasoned_ev`, and bitmask-verified `Safer Value` / `Better Odds` swaps (`find_better_alternative`).
- **Implemented Push-Aware Fractional Kelly & Per-Match Exposure Caps (`devig.py`, `leagues.py`, `basketball.py`)** replacing raw single-event scaling with push-adjusted $f^*$ capped at `5%` per match, zero Kelly on negative EV or `prices only`, and 1-per-game deduplication across balanced odds zones (`dedupe_by_game`, `interleave_by_zone`).
- **Engineered a Grade-Upgrading Code Surgeon** (`cure_code` in `codes.py`) that transforms Grade F/D/C slips into Grade B/A slips via return-preserving market swaps and compounded house-drag trimming, alongside Target Odds knapsack and Round-Robin exact win/loss bounds (`parlay_builder.py`).
- **Added Pre-Kickoff CLV, Sample-Size Proof & Walk-Forward Holdout Validation (`settle.py`, `record.py`, `backtest.py`, `bb_backtest.py`)** measuring entry-to-close probability shift (`prob_shift_pp` at `ts <= start_ms / 1000`), one-sided $t$-statistics vs $n = (2.33 \cdot \sigma / \text{edge})^2$, 95% Wilson CI calibration, and a 20% chronological out-of-sample holdout slice.
- **Verified quantitative & UI correctness** across **46 pytest modules (304 automated tests)** covering de-vigging solvers, error gating, push-aware Kelly, pre-kickoff CLV, Quant Workbench templates, security perimeter, and Bridge v6 Sportradar ingestion.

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

### 3. Push-Aware Fractional Kelly & Estimation-Error Gate
To prevent overbetting noisy estimates while accounting for push/refund legs (such as Draw No Bet and Asian Handicaps):
$$f^* = \alpha \cdot \frac{p \cdot d + p_{\text{push}} - 1}{(d - 1)(1 - p_{\text{push}})} \quad \text{and} \quad \text{gap} = p - \frac{1}{d}$$
Where $\alpha \in [0.25, 0.50]$, total stake across markets on one match is capped at `5%`, and if $\text{gap} \le \text{est\_error}$, Kelly sizing is dampened by `0.35x` (and zeroed on negative EV or `prices only`).

### 4. Pre-Kickoff CLV, Sample Size & Significance
$$\text{CLV}_{\text{shift}} = p_{\text{close}} - p_{\text{entry}}, \quad n_{\text{req}} = \left(\frac{2.33 \cdot \sigma}{\text{edge}}\right)^2, \quad t = \frac{\sqrt{n} \cdot \bar{r}}{\sigma}$$
By filtering snapshots strictly before kickoff (`ts <= start_ms / 1000`), evaluating one-sided $t$-statistics against required sample thresholds, and splitting backtests with a **20% chronological holdout slice**, CodeMatch separates genuine price-beating skill from small-sample variance.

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

## Design System & Semantic Color Tokens (**Quant Paper & Deep Slate — `v7.0`**)

CodeMatch pairs editorial typography (**Bricolage Grotesque** display, **Newsreader** serif pipeline rules, and **Plus Jakarta Sans** tabular figures) with WCAG AA/AAA tokens across its **7-Step Quant Workbench** (`quant_pipeline`, `.q-grid`, `.q-box`, `.q-ladder`):

<p align="center">
  <img src="docs/images/palette.svg" alt="CodeMatch Semantic Color System" width="100%" />
</p>

| Token / Grade | Light Mode (Quant Paper) | Dark Mode (Deep Slate) | Visual Role |
|---|---|---|---|
| **Pine Accent (`--accent`)** | `#184e45` | `#7ec8ba` | Primary brand accent, positive expectation, active step & `✓` pills |
| **Paper Canvas (`--paper`)** | `#f7f5ef` | `#0d1416` | Low-strain warm editorial paper / deep slate canvas |
| **Surface Card (`--surface`)**| `#ffffff` | `#131d20` | Quant grid boxes (`.q-box`), tables & elevated panels |
| **Grade A Toxicity** | `#17694b` | `#7cd4b0` | Ultra-low house drag ($<10\%$), sharp bettor standard |
| **Grade C Toxicity** | `#9a5416` | `#eab676` | High drag warning ($20\% - 35\%$), actionable for Code Surgeon |
| **Grade F Toxicity** | `#b0332a` | `#f28b82` | Severe toxic drag ($>55\%$ cut) or failed error gate |
| **Selection Highlight (`--sel`)**| `#f4e6d8` | `#352b22` | Warm parchment highlight for currently evaluated market row |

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
| **Testing & Reliability** | 304 automated tests across 46 test modules using `pytest`, covering de-vigging (`devig.py`), error-gated reasoning, push-aware Kelly, Grade F curing, bridge v6, independent prediction (Elo, Dixon-Coles, Basketball), 20% holdout backtesting, security, and UI routes. |

---

## Repository Structure Overview

```text
├── app/
│   ├── analysis/             # Quantitative algorithms (pure mathematical models)
│   │   ├── devig.py          # Break-even 1/d, Proportional/Power/Shin de-vig, push-aware Kelly & sample n
│   │   ├── reasoning.py      # SportyBet-native reasoning, est_error gating, divergence guard & swaps
│   │   ├── parlay_builder.py # Target odds, Round-Robin & exact min/max return + EV% scenarios
│   │   ├── target.py         # Dynamic programming knapsack optimization & margin_pct totals
│   │   ├── settle.py         # Pre-kickoff CLV, prob_shift_pp, t_stat & refund leg settlement
│   │   ├── codes.py          # Booking-code review & Grade F -> B/A cure_code
│   │   ├── alternatives.py   # Safer/riskier line substitution & pricing consistency check
│   │   ├── markets.py        # 4-coordinate scoreline outcome state engine
│   │   ├── features.py       # Leak-free feature store + Sportradar stats overlay
│   │   ├── elo.py            # Independent Elo ratings (home +65, goal-diff K-factor)
│   │   ├── dc_model.py       # Dixon-Coles model (time-decay, Empirical-Bayes, rest-day adj.)
│   │   ├── poisson.py        # Implied Dixon-Coles Poisson model + non-goal Shin/smart de-vigging
│   │   ├── basketball_model.py / bb_rating.py / bb_elo.py / bb_backtest.py
│   │   ├── value.py          # EV = p*O - 1, est_error clearance, 0.35x dampening & Kelly caps
│   │   ├── acca.py           # Correlation-aware accumulator builder
│   │   └── backtest.py       # Walk-forward chronological backtester with 20% holdout slice
│   ├── routes/               # Flask blueprints (codes, leagues, games, results, bridge, models, basketball, simple)
│   ├── sources/              # SportyBet bridge v6, Sportradar GISMO, football-data.co.uk, ESPN, Basketball
│   ├── templates/            # Jinja2 templates (Quant Workbench v7.0 + Light/Dark modes)
│   ├── static/css/           # Design system (Quant Paper & Slate tokens, ladders, 2-tier drawers)
│   ├── config.py             # Host authorization, database paths, and upload limits
│   ├── db.py                 # SQLite schema migration and WAL performance configuration
│   └── store.py              # Repository pattern for entities and odds history
├── docs/images/              # Banners, architecture visuals, and SVG color/grade cards
├── tests/                    # 46 automated test modules (304 tests) covering all modules
├── Dockerfile                # Production multi-stage container build
├── render.yaml               # 1-click Render blueprint specification
├── start.bat / start.sh      # Zero-config local execution scripts
└── README.md                 # Primary project documentation
```