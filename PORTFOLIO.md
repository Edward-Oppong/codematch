# CodeMatch · Quantitative Sports Odds Analytics & Accumulator Optimization Platform

> **One-Line Summary:** A full-stack quantitative sports-odds analytics platform built in Python, Flask, SQLite, and NumPy to audit bookmaker booking codes, analyze market margins, estimate accumulator probabilities, and construct constrained selection combinations.

---

## CV / Resume Bullets

- **Designed and developed a full-stack quantitative analytics platform** (`v3.0`) for bookmaker odds analysis, independent match modelling, accumulator auditing, and constrained selection optimization using Python 3.12, Flask, SQLite (WAL mode), and NumPy.
- **Implemented probability and bookmaker-margin calculations**, including market overround normalization (`1 / odds`), expected-return estimation, and independence-based accumulator probability modelling.
- **Developed a combinatorial target-odds optimization engine** (`target.py`) using dynamic programming (validated against brute-force search on small pools) to identify high-estimated-probability combinations meeting target odds constraints.
- **Built outcome-based market analysis** (`markets.py`) to identify logical implications, contradictions, refund-aware markets, and safer alternatives across supported betting markets.
- **Integrated a Dixon–Coles-style implied Poisson model** (`poisson.py`, ρ=−0.11), odds movement tracking, closing-line comparisons, and market-family statistical calibration with Wilson score confidence intervals.
- **Built an independent prediction engine** — Elo ratings (`elo.py`) and a full Dixon-Coles attack/defense model (`dc_model.py`) with exponential time-decay (ξ=0.0025), Empirical-Bayes shrinkage, and rest-day adjustments — to produce match-outcome probabilities derived independently of bookmaker prices.
- **Implemented genuine `EV = p×O − 1` value detection** (`value.py`) with market-prior shrinkage, extreme-disagreement guard (>18pp difference blocks Kelly sizing), and Quarter-Kelly stake recommendations capped at 5%.
- **Engineered a walk-forward chronological backtester** (`backtest.py`) using incremental O(N) Elo, per-date Dixon-Coles refits, and result caching — producing Brier score, log-loss, Brier Skill Score, flat ROI, max drawdown, and avg CLV with no look-ahead bias.
- **Designed a correlation-aware accumulator builder** (`acca.py`) detecting same-match contradictions via bitmask and Dixon-Coles score-matrix correlation, with variance controls (`max_total_odds=15×`, `min_ev=0.02`, `max_per_league=2`).
- **Imported and normalised historical match data** from `football-data.co.uk` (12 leagues, gzip support, idempotent upserts) with 50+ team alias normalisations and a leak-free chronological feature store (`features.py`).
- **Engineered a modular data architecture** with SQLite Write-Ahead Logging, a client-side browser data ingestion bridge, and an automated `pytest` suite (192 tests).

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
| **Testing & Reliability** | 192 automated tests using `pytest`, covering market models, independent prediction (Elo, Dixon-Coles), value detection, backtesting, accumulator correlation, security, and UI routes — tested against real-world SportyBet JSON fixtures and football-data.co.uk CSVs. |

---

## Repository Structure Overview

```text
├── app/
│   ├── analysis/             # Quantitative algorithms (pure mathematical models)
│   │   ├── parlay_builder.py # Target odds, staggered hedging, barbell portfolios, round-robin
│   │   ├── target.py         # Dynamic programming knapsack optimization
│   │   ├── settle.py         # Automatic scoreline & refund leg settlement
│   │   ├── alternatives.py   # Safer & riskier line substitution logic
│   │   ├── markets.py        # 4-coordinate scoreline outcome state engine
│   │   ├── features.py       # Leak-free chronological feature store
│   │   ├── elo.py            # Independent Elo ratings (home +65, goal-diff K-factor)
│   │   ├── dc_model.py       # Dixon-Coles model (time-decay, Empirical-Bayes, rest-day adj.)
│   │   ├── value.py          # EV = p*O - 1 detection, market-prior shrinkage, Kelly caps
│   │   ├── acca.py           # Correlation-aware accumulator builder
│   │   └── backtest.py       # Walk-forward chronological backtester
│   ├── routes/               # Modular Flask blueprints (codes, leagues, games, results, bridge, models)
│   ├── sources/sportybet/    # Client-side DOM parsing & bookmarklet payload generators
│   ├── sources/football_data/# football-data.co.uk historical CSV importer
│   ├── templates/            # Clean Jinja2 templates & unified 4-step betting pipeline
│   ├── static/css/style.css  # Modern design system (tokens, floating dock, responsive layout)
│   ├── config.py             # Host authorization, database paths, and upload limits
│   ├── db.py                 # SQLite schema migration and WAL performance configuration
│   └── store.py              # Repository pattern for entities and odds history
├── tests/                    # 192 automated tests covering all modules
├── Dockerfile                # Production multi-stage container build
├── render.yaml               # 1-click Render blueprint specification
├── start.bat / start.sh      # Zero-config local execution scripts
└── README.md                 # Primary project documentation
```
