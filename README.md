# CodeMatch `v7.0`

> **Current flow, December 2026.** The source of truth is [ARCHITECTURE.md](ARCHITECTURE.md). Games are decided only once their team stats are in. Each game gets one decision (the program shortlists, Groq takes one option or leaves the game out, and a swap is applied, never offered as a second set of odds). Value Singles is the full market list, reached from Today. Parts of this document describe the earlier layout.

<p align="center">
  <img src="docs/images/codematch-hero.jpg" alt="CodeMatch Quantitative Sports Odds Analytics Banner" width="100%" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Version-7.0-184e45?style=for-the-badge" alt="Version 7.0" />
  <img src="https://img.shields.io/badge/Python-3.12-161b1d?style=for-the-badge&logo=python&logoColor=7ec8ba" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/Flask-3.0+-184e45?style=for-the-badge&logo=flask&logoColor=white" alt="Flask" />
  <img src="https://img.shields.io/badge/SQLite-WAL%20Mode-545d60?style=for-the-badge&logo=sqlite&logoColor=white" alt="SQLite WAL" />
  <img src="https://img.shields.io/badge/Tests-46%20Suites%20%7C%20304%20Cases-184e45?style=for-the-badge" alt="Pytest Suite" />
</p>

**Quantitative Sports Pricing Workbench, SportyBet-Native Reasoning & Accumulator Optimization Platform**

CodeMatch is a quantitative sports-pricing workbench for **Football & Basketball**. Every market quote is decomposed into break-even probabilities ($q = 1/d$), stripped of bookmaker margin via **Shin**, **Power**, and **Proportional** normalization (`devig.py`), tested against explicit model estimation-error bands (`prob_gap > est_error`), sized with **push-aware fractional Kelly** capped at `5%` per match, cured from Grade F toxic slips into Grade B/A tickets (`codes.py`), and verified through **pre-kickoff Closing Line Value (CLV)** and sample-size $t$-tests.

Rather than offering ungrounded "tips", CodeMatch applies quantitative pricing discipline — **Shin/Power de-vigging, estimation-error gating, >10pp consensus divergence dampening, push-aware Kelly sizing, pre-kickoff CLV tracking, combinatorial knapsack search, and return-preserving Code Surgery** — to separate genuine edge from house margin and random noise.

Data ingestion operates client-side via a zero-dependency browser bookmarklet (**CodeMatch Bridge v6**) with constant-time token verification, automatic Sportradar GISMO token caching (`sr_token`), and league/game stats sync.

---

<p align="center">
  <img src="docs/images/reasoning-architecture.jpg" alt="CodeMatch v6.0 Reasoning and Code Surgeon Pipeline" width="100%" />
</p>

---

## Technical Stack & Architecture

- **Backend:** Python 3.12, Flask, Werkzeug, NumPy (vectorized odds & combinatorial searches).
- **Data Persistence:** SQLite3 with Write-Ahead Logging (`PRAGMA journal_mode=WAL`), memory temp stores, and fast local queries across imported leagues.
- **Frontend:** Pure HTML5, Jinja2, Vanilla CSS3 (`Quant Paper & Deep Slate v7.0` design system with system light/dark themes, 7-step interactive pipeline, and zero frontend framework dependencies).
- **Security:** Host authorization (`ALLOWED_HOSTS`), DNS rebinding mitigation, origin validation, CSRF protections, and client-side bridge token checks.
- **Quality Assurance:** Automated unit and integration test suite (`pytest`, 46 test modules / 304 test cases covering Shin/Power de-vigging, error gating, push-aware Kelly, market bitmasks, SportyBet reasoning, Grade F curing, bridge v6, security, Quant Workbench UI routes, independent prediction, 20% holdout backtesting, and pre-kickoff CLV).
- **Market Normalization & Error Gating (`app/analysis/devig.py`, `app/analysis/reasoning.py`):** De-vigs quotes using **Proportional**, **Power**, and **Shin** normalization (`compare_methods`), guards against >10pp divergence from de-vigged fair priors, requires `prob_gap > est_error` for `STRONG` ratings and full fractional Kelly (`0.35x` dampening otherwise; `0` on `prices only` or negative EV), and exposes `fair_odds`, `reasoned_ev`, `kelly_frac`, `n_required`, and same-match `Safer Value` / `Better Odds` upgrades (`find_better_alternative`).
- **Unified Pre-Selection & Per-Match Exposure Caps (`dedupe_by_game`, `interleave_by_zone`):** Value Singles (`/leagues/singles`, `/basketball/singles`) and `/models/` evaluate all eligible candidates per match *before* picking 1 selection per game (`event_id` + normalized `(home, away, start_ms)`), sizing stakes via push-aware Kelly capped at `5%` per event across `Lower Risk`, `Medium`, and `Higher Risk` zones.
- **Grade-Upgrading Code Surgeon (`cure_code` in `app/analysis/codes.py`):** Two-stage surgery (return-preserving leg swaps + compounded house-drag trimming) that upgrades Grade F/D/C slips to **Grade B+** (`<=20%` cut) or **Grade A** (`<=10%` cut).
- **Independent Prediction & Out-of-Sample Holdout (`elo.py`, `dc_model.py`, `backtest.py`, `bb_backtest.py`):** Elo, Dixon-Coles Poisson, and Basketball rating/Elo models evaluated with walk-forward chronological backtesting plus a **20% holdout slice** reserved from optimization.

### System Architecture Diagram

```mermaid
flowchart TD
    subgraph Client ["Client Browser Environment"]
        SB["SportyBet Web + Sportradar Widget"]
        BM["CodeMatch Bookmarklet (Bridge v6)"]
        SB -->|Odds JSON + Sportradar GISMO Token| BM
    end

    subgraph Security ["Security & Verification Perimeter"]
        AUTH["Constant-time Token Validator"]
        REBIND["Host & DNS Rebinding Filter"]
        SRTOK["Short-lived Sportradar Token Cache"]
        BM -->|HTTP POST with Secret Key| AUTH
        AUTH --> REBIND
        REBIND --> SRTOK
    end

    subgraph Core ["CodeMatch Analytics Platform (Python 3.12 / Flask)"]
        INGEST["Bridge Ingestion API (/bridge)"]
        REBIND --> INGEST
        PARSER["Odds, Margin & Sportradar Parser"]
        INGEST --> PARSER

        subgraph Engines ["Algorithmic Decision Engines"]
            REASON["SportyBet Reasoning & Better-Odds Engine"]
            PB["Parlay Suite: Knapsack & Round-Robin"]
            SURG["Code Surgeon: Grade F -> Grade B/A Cure"]
            VAL["Balanced Value Singles (Odds-Neutral + Kelly)"]
            CLV["CLV Tracker, Wilson Calibration & Rollover"]
        end

        PARSER --> Engines

        subgraph Storage ["Persistent Data Layer"]
            DB[("SQLite 3 (WAL Mode, Memory Temp Store)")]
        end

        Engines <--> DB
    end

    subgraph UI ["User Interface Layer (Quant Workbench v7.0)"]
        SIDEBAR["4-Group Quant Sidebar Navigation"]
        DOCK["Sticky Floating Booking Dock"]
        STEPPER["7-Step Quantitative Pricing Pipeline"]
        QUEUE["1-Click Code Dispatcher"]
        Engines --> UI
        QUEUE -.->|Dispatch Optimized Slips| BM
    end

    style Client fill:#f2f4f1,stroke:#4a5650,color:#16211c
    style Security fill:#fef7e8,stroke:#b57a1e,color:#16211c
    style Core fill:#ffffff,stroke:#1f6b4a,color:#16211c
    style Engines fill:#e2efe7,stroke:#1f6b4a,color:#16211c
    style Storage fill:#e4f1e8,stroke:#276c44,color:#16211c
    style UI fill:#f2f4f1,stroke:#1f6b4a,color:#16211c
```

---

## Visual Design System & Quantitative Cues

CodeMatch uses calibrated semantic colors across Light (`Quant Paper`) and Dark (`Deep Slate`) themes to communicate quantitative reality at a glance:

<p align="center">
  <img src="docs/images/palette.svg" alt="CodeMatch Color Token Palette and Verdict Badges" width="100%" />
</p>

### 1. Acca Toxicity Color Matrix & Code Surgeon Cure
Visualizes the compounded house cut ($1 - \prod(1 - m_i)$) and how `cure_code` upgrades toxic Grade F slips:

<p align="center">
  <img src="docs/images/toxicity-grades.svg" alt="Accumulator Toxicity Grades A through F and Surgeon Cure" width="100%" />
</p>

| Grade | Compounded Margin | Retained Value | Status Meaning |
|:---:|:---:|:---:|---|
| **Grade A** | $< 10\%$ | $\ge 90\%$ | **Elite / Ultra-Low Drag:** Sharp parlay standard. |
| **Grade B** | $10\% - 20\%$ | $80\% - 90\%$ | **Moderate Drag:** Default Code Surgeon target (`?cure=B`). |
| **Grade C** | $20\% - 35\%$ | $65\% - 80\%$ | **High Drag:** Compounded house edge eats up to 35% of stake. |
| **Grade D** | $35\% - 55\%$ | $45\% - 65\%$ | **Severe Drag:** Bookmaker keeps up to 55% before kickoff. |
| **Grade F** | $> 55\%$ | $< 45\%$ | **Toxic:** House extracts over half the ticket value. Target for Code Surgeon. |

### 2. Odds Zones & Balanced Value Singles Spectrum

<p align="center">
  <img src="docs/images/odds-zones.svg" alt="CodeMatch Balanced Odds Zones" width="100%" />
</p>

| Zone | Odds Range | Implied Chance | Color Code | Characteristics |
|---|:---:|:---:|:---:|---|
| **Very Short** | $< 1.10$ | $> 90.9\%$ | `Slate` | Heavy tail risk with minimal payout yield |
| **Lower Risk** | $1.10 - 1.49$ | $67.1\% - 90.9\%$ | `Emerald` | Double chance, heavy favorites, Over 1.5 Goals |
| **Medium** | $1.50 - 1.99$ | $50.3\% - 66.7\%$ | `Ochre` | Even-odds matchups, BTTS Yes/No, Draw No Bet |
| **Higher Risk** | $\ge 2.00$ | $< 50.0\%$ | `Crimson` | Underdogs, draws, high-variance proposition lines |

### 3. Visual Component Mockups

#### The Chance Hero (Code Audit Interface)
```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│  1 in 315                            ● ● ○ ○ ○ ○ ○ ○ ○ ○   Total Odds:       18.42     │
│  chance this code wins (0.32%)       ○ ○ ○ ○ ○ ○ ○ ○ ○ ○   Back per 1:       0.68      │
│                                      ○ ○ ○ ○ ○ ○ ○ ○ ○ ○   SportyBet keeps:  32%       │
│                                      ○ ○ ○ ○ ○ ○ ○ ○ ○ ○   Acca Toxicity:    Grade C   │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

#### Sticky Floating Booking Dock
```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│  📦 4 selections ticked  │  Total Odds: 4.85  │  Chance: 1 in 5 (20.6%)  │  [Make Code ⚡] │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

---

## CodeMatch 3.0 Architecture

CodeMatch v3.0 adds an **independent prediction layer** so value detection is based on the platform's own models, not bookmaker-derived probabilities.

### Five-Phase Quantitative Pipeline

| Phase | Module | What it does |
|---|---|---|
| **1 — Data Foundation** | `app/sources/football_data/`, `app/analysis/features.py` | Imports `football-data.co.uk` CSVs (12 leagues, gzip), normalises team names via 50+ aliases, builds a leak-free chronological feature store |
| **2 — Independent Prediction** | `app/analysis/elo.py`, `app/analysis/dc_model.py` | Elo ratings (home +65, goal-diff K-factor) + Dixon-Coles attack/defense model (exponential decay ξ=0.0025, Empirical-Bayes shrinkage, rest-day adjustment ±4%) |
| **3 — Value Detection** | `app/analysis/value.py`, `app/analysis/devig.py` | Shin/smart de-vigging, `EV = p×O − 1` with market-prior shrinkage, `est_error` gate (0.35× dampening inside error band), extreme-disagreement guard (>18pp blocks Kelly), push-aware fractional Kelly (capped 5%) |
| **4 — Accumulator Intelligence** | `app/analysis/acca.py` | Same-match contradiction bitmask + DC score-matrix correlation, `max_total_odds=15×`, `min_ev=0.02`, `max_per_league=2` |
| **5 — Backtesting & Holdout** | `app/analysis/backtest.py` | Walk-forward chronological backtest + 20% out-of-sample holdout: Brier score, log-loss, BSS, flat ROI, max drawdown, avg CLV, `t_stat`, and `n_required` |

The `/models/` route (`app/routes/models.py`) exposes this full pipeline — CSV import, backtest figures, calibration table, and EV scanner — in one dedicated UI.

---

## Core Capabilities

### 1. Custom Parlay Generation Suite (`/leagues/parlay`)
Builds slips algorithmically using four selection strategies:
- **Target Odds Optimizer:** Dynamic knapsack algorithm that searches available candidate picks across selected leagues to find the highest-estimated-probability combination (independence-based estimate, at most one leg per match) whose total odds meet or exceed a target multiplier (e.g. 3.0x, 10.0x).
- **Time-Staggered Accumulator Construction:** Constructs chronological accumulator chains with configurable kickoff intervals ($\ge 90$ minutes) so earlier legs settle before later ones kick off, enabling optional cash-out or manual hedging decisions.
- **Zone-Structured Portfolio Builder:** Rule-based portfolio construction strategies:
  - *Barbell / Anchor-Engine:* High-probability anchors paired with higher-odds multipliers.
  - *Core-Satellite System:* Conservative match selections balanced by targeted alternative lines.
- **Round-Robin & Systems Generator:** Combinatorial expansion ($\binom{N}{2}, \binom{N}{3}$, etc.) into Doubles, Trebles, and system covers with exact best-case / worst-case return bounds (`min_return`, `max_return`), `exp_return`, `margin_kept_pct`, and `ev_pct`.

### 2. Global Batch Code Surgeon & Grade-Upgrading Cure (`/codes/batch-surgeon`)
Under the independent-leg expected-return model, multi-leg accumulators compound bookmaker margin ($1 - \prod (1 - m_i)$). For example, a 10-leg slip where each leg carries an 8% margin has an estimated expected payout of **43.4%** per unit staked (an estimated expected loss of **56.6%**).
- **Toxicity Grading:** Scans all saved booking codes and grades them from **Grade A** (low margin) to **Grade F** (high compounded drag).
- **Return-Preserving Leg Curing & Drag Trimming (`cure_code`):** Upgrades Grade F/D/C slips to **Grade B+** (default) or **Grade A**:
  1. Replaces toxic legs (`ret < 0.92`) with higher-return / safer alternatives on the same match (scanning both safer coverage picks and clean modeled markets).
  2. Trims excess high-drag legs when compounded house edge keeps the ticket below the target grade, surfacing both swapped and trimmed modifications.
- **Joint Probability Boost:** Computes before-and-after win probability and toxicity grade improvements (`Grade F → Grade B/A`) and dispatches cured codes back to SportyBet in 1 click.

### 3. Balanced Value Singles & SportyBet-Native EV Scanner (`/leagues/singles`, `/basketball/singles`, `/models/`)
Finds single-match selections across all imported games where expected value, error clearance, and house margin are strongest:
- **Unified Pre-Selection & Zero Duplicates:** Evaluates all eligible picks across each game *before* selecting 1 pick per match (`dedupe_by_game`), preventing duplicate games with conflicting odds.
- **Odds-Neutral Ranking & Balanced Zone Mix (`by=reasoned`):** Ranks by `reasoned_ev`, house return, confidence, steam, and calibration without `1.15` short-odds bias, and interleaves picks across **Lower Risk**, **Medium**, and **Higher Risk** zones (`interleave_by_zone`) unless filtered to a specific Odds Zone.
- **Push-Aware Fractional Kelly & Error Gating:** Computes $f^* = \alpha \cdot \frac{p \cdot d + p_{\text{push}} - 1}{(d - 1)(1 - p_{\text{push}})}$ using `reasoned_prob`, enforces a `5%` max stake cap per match, zeroes negative EV or `prices only` picks, and visually distinguishes error-clearing stakes (`.q-stake`) from passed candidates (`Pass`).
- **Two-Tier Progressive Disclosure & Pricing Ladders:** Primary controls (`SportyBet picks` / `All`, `Target / Kelly`, `Zone`) sit above compact `.q-ladder` rows (`Quote 1/d`, `Norm Fair`, `Model ± Err`, `EV / Gap`, `Stake / Pass`), while tuning knobs fold cleanly inside `.q-adv-drawer`.
- **SportyBet-Native & Historical EV Scanner (`/models/`):** Displays **SportyBet-Native Reasoned Picks** out-of-the-box alongside independent Elo/DC +EV scans when historical data is imported.

### 4. Pre-Kickoff CLV, Sample-Size Proof & Personal Calibration (`/results/`, `/my-results`)
- **Pre-Kickoff Closing Line Value (`settle.py`, `record.py`):** Compares entry odds strictly against closing odds logged before kickoff (`ts <= start_ms / 1000`), surfacing average entry-to-close probability shift (`prob_shift_pp`) across both settled bets and shown picks.
- **Sample-Size & $t$-Statistic Significance Gate (`devig.py`):** Computes $n_{\text{required}} = (2.33 \cdot \sigma / \text{edge})^2$ and sample $t$-stat with a live `.q-progress` bar (`n / n_required`), making explicit how many positions are needed to distinguish genuine edge from luck.
- **Calibration Engine:** Benchmarks empirical win rates against probabilities across each market family with a 95% Wilson score confidence interval.
- **Risk & Concentration Monitoring:** Tracks single-market concentration ($>60\%$) and bankroll thresholds.

### 5. Automated Results & Predictions Settlement Hub (`/results/settlement`)
- **Scoreline Settlement Engine:** Ingests completed match scorelines and automatically determines winning/losing outcomes across all placed and saved bets.
- **Predictions vs. Reality Audit:** Compares empirical outcomes against implied chances across full-time 1X2, Over/Under lines, and Double Chance to verify accuracy over time.
- **Manual Settlement Tools:** One-click settlement modal for non-score prop markets (Cards, Corners, Player props) where official automated feeds are unavailable.

### 6. Dedicated Community Code Hub & Section 02 Shin Inspector (`/codes/hub`, `/games/<event_id>`)
- **Trending Slip Curation:** Displays public SportyBet booking codes filtered and ranked by community popularity, win probability, or expected return.
- **Toxicity Badges & Health Scoring:** Immediately flags community tickets carrying Grade D or Grade F house margins before betting.
- **Crowd Consensus Generator:** Synthesizes the most popular selections across all active community slips into an optimized consensus ticket, with **No Unders** and **Min Return** value filtering.
- **Combined Quantitative Signals & Shin Normalization (`app/analysis/devig.py`, `app/analysis/poisson.py`):**
  - **Section 02 De-Vigging Inspector (`/games/<event_id>`):** Displays Break-even ($1/d$), **Proportional**, **Power** ($k$), and **Shin** ($z$) implied probabilities side by side across complete markets (especially lopsided 1X2 & totals) to strip favourite–longshot bias.
  - **Dixon-Coles Implied Poisson Engine (`app/analysis/poisson.py`):** Fits team expected goals ($\lambda_{\text{home}}, \lambda_{\text{away}}$) from Shin-normalized `1 / odds` on 1X2 and O/U 2.5 anchors (explicitly excluding team totals / combos) with a Dixon-Coles low-score correlation ($\rho = -0.11$), plus direct 1st-half fitting (`_fit_half_event`). Re-prices totals, handicaps, combos, and complete non-goal markets onto one unbiased `rank_prob` surface that feeds `target.py`, `picks.py`, `flow.py`, `consensus.py`, and `parlay_builder.py`.
  - **Steam + Value Combo:** Badges and ranks picks where odds shortened since first import while retaining low house margin.
  - **Calibration-Adjusted Ranking:** Optionally layers settled market-family performance (`calibrate.py`) on top of `rank_prob`.

---

## Deployment & Setup

CodeMatch is designed to run seamlessly both **locally** (zero-config desktop tool) and in the **cloud** (Render, Docker, Railway).

### Local Execution (Desktop)

#### Windows
Double-click `start.bat`. On first launch, it automatically initializes the virtual environment, installs requirements, and launches your browser at `http://127.0.0.1:5000`.

#### Mac / Linux
```bash
chmod +x start.sh
./start.sh
```

#### Manual Setup
```bash
python -m venv venv
# Windows:
venv\Scripts\activate
# Mac / Linux:
source venv/bin/activate

pip install -r requirements.txt
python run.py
```
Open [http://127.0.0.1:5000](http://127.0.0.1:5000) in your browser. Run test suite: `pytest`.

---

### Cloud Deployment (Render.com)

CodeMatch includes native `render.yaml` configuration for 1-click cloud deployment:

1. Push your CodeMatch repository to **GitHub**.
2. Log into [Render.com](https://render.com) and click **New → Blueprint** (or **New Web Service**).
3. Connect your repository. Render automatically reads `render.yaml`:
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `gunicorn run:app --bind 0.0.0.0:$PORT --workers 2 --timeout 120`
   - **Environment Variables:** `CODEMATCH_ALLOWED_HOSTS=*`, `PYTHON_VERSION=3.12.0`
4. Click **Deploy**. Your live CodeMatch web instance is accessible from anywhere.

#### Persistent Storage on Render
The SQLite database stores all imported matches, odds histories, and betting records in `./data/codematch.db`. For production deployments with persistent storage across container rebuilds:
- Attach a **Render Persistent Disk** mounted at `/var/data`
- Set environment variable: `CODEMATCH_DB=/var/data/codematch.db`

---

### Docker Deployment

A lightweight, multi-stage `Dockerfile` is included:

```bash
# Build Docker image
docker build -t codematch .

# Run container
docker run -d -p 5000:5000 -v $(pwd)/data:/app/data --name codematch codematch
```
Open [http://localhost:5000](http://localhost:5000).

---

**How the button reaches the app.** The bookmark asks the app on your computer (127.0.0.1) what to fetch and sends the
responses back. The app only accepts those calls from sportybet.com pages carrying its own secret key, which is built
into your bookmark; another website can't read from it or add to it. The first time, your browser may ask whether
sportybet.com may access devices on your local network: allow it. If the app moves to another port, drag the button
again from the Import page. When the bookmark's own code changes in an update, the app notices the old version
and asks you to drag the new one. (Version 3, for fetching Code Hub codes' games in the same trip, needs this once.)

The app only listens on this computer (127.0.0.1), only answers requests addressed to 127.0.0.1 or localhost (so a
website that points its own name at your computer, "DNS rebinding", is refused), rejects form posts the browser marks
as cross-site, keeps the bookmark's key out of the terminal log, and runs with debug mode off. Debug mode shows an error page that
lets whoever can see it run code on your machine, so turn it on only while developing (`CODEMATCH_DEBUG=1`); the app
refuses to start with debug mode on a non-local address. Change the address with `CODEMATCH_HOST` and the port with
`CODEMATCH_PORT`.


## Information Architecture & Dedicated Pages

The platform is organized around the **Quant Workbench Sidebar** (`Quant` badge) with 4 clear decision groups and zero redundancy between features:

### 1. Everyday Edge
- **🎯 Today (`/today`):** Clean daily picks clearing error bands with one-click code creation.
- **🔎 Check a code (`/check`):** Paste any booking code for instant margin, probability, and safer-swap audit.
- **🧾 Build a slip (`/build`):** Fast target-odds slip assembly from everyday filters.
- **📈 My results (`/my-results`):** Settled picks, CLV shift, and sample-size proof progress.

### 2. Pick by hand & Match Lab
- **🎯 FB Value Singles (`/leagues/singles`) & 🏀 BB Value Singles (`/basketball/singles`):** Single-match +EV scanners with push-aware fractional Kelly stakes, 5% per-match exposure caps, `.q-ladder` breakdowns, and 2-tier `.q-adv-drawer` filters.
- **📊 Leagues (`/leagues/`, `/leagues/parlay`, `/leagues/margins`, `/basketball/`):** Directory, market screener (`?mode=screen`), lowest-margin finder, and 4-strategy algorithmic parlay builder.
- **⚽ FB Games & Steam (`/games/`, `/games/steam`) & 📈 BB Games & Steam (`/basketball/games`):** Match directory, real-time steam monitor, and Section 02 Shin vs Power vs Proportional market inspector (`/games/<event_id>`).

### 3. Margin & Slip Audit
- **📋 Codes & Hub (`/`, `/codes/hub`, `/codes/fixtures`):** Personal saved codes, community feed, toxicity grading, and shared fixtures across codes.
- **🩺 Batch Surgeon (`/codes/batch-surgeon`):** Global multi-ticket curing engine (`cure_code`) upgrading Grade F/D/C slips to Grade B/A.
- **🔀 Mixed FB + BB Slip (`/codes/combo`):** Combined Football + Basketball slip builder with correlated risk checks.

### 4. Proof & Bankroll & Models
- **💰 Bankroll, CLV & Sizing (`/results/`, `/results/settlement`):** Promoted CLV / sample-size proof (`t_stat`, `n_required`, `prob_shift_pp`), 95% Wilson CI calibration, bankroll limits, and predictions vs. reality settlement hub.
- **⚙️ Import & Settings (`/import/`):** Sandboxed Bridge v6 installation, Sportradar GISMO cache, and bankroll / Kelly preferences.
- **📖 Full guide (`/codes/guide`) & Models (`/models/`, `/basketball/models`):** Historical data import, walk-forward + 20% holdout backtest reports, and independent Elo/Dixon-Coles EV scans.
Two legs on the same game are both kept, and their joint chance is worked out together rather than multiplied: exactly
when one implies the other, when they contradict, or when the combination is itself a priced market; otherwise it's
an estimate and the review says so.

**Fixtures across codes** (from the Codes page). Every game that appears in two or more saved codes, most shared
first: each pick the codes made on it, how many codes chose it, the odds each code had, its chance and return,
whether the codes contradict each other, the safest pick any code chose, and the common-ground pick (the
best-priced pick in the market that wins whenever the majority's picks win). It also builds a code from the
fixtures, optionally only those where the codes don't contradict each other: the safest or common-ground pick on
every fixture, or (the default) the highest chance for a total odds you choose, picked from what the codes chose,
optionally with at least a given number of legs. Picks on games not imported are marked "odds from code", with how
old those odds are.
"Make a SportyBet booking code" turns it into a real code with the CodeMatch button. 20 codes are compared in well
under a second.

**Leagues.** First fetch the league list (once), then tick the leagues you follow and press "Fetch the ticked leagues
with the CodeMatch button". The review shows one pick per game for the dates, markets (goals, bookings, corners) and
odds zone you choose; the row of league buttons above it narrows it to the leagues you tick. The right-hand columns
show what a code made of those picks would look like as legs are added. Set a **target** ("the code should win at
least 70% of the time") and it marks where to stop: the most likely picks are added until one more would take the
code below the target, with that code's chance, odds and return shown above the list.
Or set **total odds** ("highest chance for odds of at least 3"): out of every pick inside the filters, at most one
per game, it finds the code that reaches those odds and wins most often, next to what stacking the most likely
picks would give. The chance filter then works as a minimum for every leg.
**Choose the bet, find the teams** (the second tab on Leagues) works the other way round: tick the bets you want,
grouped as team goals, match goals, both teams to score, double chance, team corners, team bookings and other markets
(half-time, handicaps, combinations and the rest, from games fetched in full), and it lists every team or game that
offers them. Team bets merge SportyBet's home and away markets, so each row names the team, its opponent and whether
it plays at home. Filters: home or away teams only, an odds range, a minimum chance, one selection per match, and
leaving out selections that contradict another from the same match. The main tool is "find the highest-chance
selections for total odds of at least X with at most N selections": it shows the best code for each number of
selections, ranked by estimated chance, with a button to make any of them.
What the numbers are: *odds* are SportyBet's displayed odds; *chance* is the probability SportyBet sends with each of
its odds (its own estimate, margin taken out), shown only when that market's probabilities add up to a whole number
(1, or 2 for double chance), otherwise "not given" and never used in the search; *margin* is worked out from every
outcome of the whole market, and shown only when they are all on offer. A code's chance is an estimate that multiplies
the selections' chances, assuming the games don't affect each other (`independent_estimate`); the search uses at most one selection per match,
because legs on the same match aren't independent. Note the distinction between CodeMatch's two modes:
- **Legacy Odds-Audit Views (`/leagues/`, `/codes/`):** Use SportyBet's own de-vigged probabilities (and `poisson.py` implied Dixon-Coles fitted from SportyBet's 1X2 + O/U 2.5 odds) to measure relative house margin and overround.
- **Independent Prediction Engine (`/models/`, v3.0):** Trains independent Elo (`elo.py`) and Dixon-Coles (`dc_model.py`) models strictly on historical match results (from `football-data.co.uk`, ESPN boxscores, and settled SportyBet results) — using zero bookmaker odds as model inputs.
**Where SportyBet keeps least** (linked from Leagues) shows the average margin for every kind of market and every
league over the saved games, split by odds zone, smallest first: where to look for picks that cost least.
You can now set a **Target Odds** directly on this page to automatically build an optimal booking slip composed
strictly of picks from these lowest-margin markets (&lt;10% cut), complete with live odds, combined chance, and
one-click SportyBet booking code generation.

**Value Singles Scanner** (the third tab on Leagues) is the quantitative advantage alternative to high-margin accumulators.
Instead of stacking legs that multiply the bookmaker's house edge, it scans across all saved matches to find the individual
selections where SportyBet takes the smallest margin (highest expected return / back per 1 staked). It displays the exact house
margin, expected return, and mathematical Quarter-Kelly stake recommendation for each pick, with one-click booking code generation.
**Making a booking code:** tick picks in that list (the ones inside your target come ticked) and press "Make a
SportyBet booking code from the ticked picks"; or, on a code's review, "Make a SportyBet booking code from this
version" after raising its chance. The CodeMatch button asks SportyBet to create the code and the new code is shown
in the app. Before making it, the same trip fetches each game in the code again, and the app then shows next to
the new code which picks' odds moved since you built it and which are no longer on offer (SportyBet may leave those
out). It only creates the code: checking it and deciding whether to stake stays with you, on SportyBet.

**Games.** The list can be narrowed by team and by league. Every market in one game, by family and zone. Click a pick to see the picks that do at least as well in
every result (safer) and those that win on only part of it (riskier), with the odds you give up or gain, plus the
pick's odds over time. The biggest odds moves since the first import are listed, and an "Other markets" tab shows
player and timing markets with their odds and chances (searchable by player).
**Odds Steam & Line Movement Tracker** (`/games/steam`) shows the picks that have moved most since first import:
direction (drifting out or steaming in), absolute and percentage move, and the full history of each pick. A "steam"
move — odds shortening sharply — signals that sharp money has moved the market. Drifting odds are a warning that
the bookmaker has repriced away from your code's assumption. Filter by direction (all / in / out) and minimum
percentage move.

**Results.** Record what you staked on a code (from its review or here). When a finished game is imported, its goal
legs settle on their own from the half-time and full-time score; bookings, corners and other markets are marked by
hand, on Results or right on the code's review, where each leg shows won, lost or void, with Undo for a hand-made
mark. Early-payout legs (1X2 2UP / 1UP) settle as won when their team wins and as lost when it never scored enough to
lead by the margin; otherwise they're marked by hand. The **Code Hub track record** counts every finished Code Hub
code, played or not, as if 1 had been staked on each: wins against what SportyBet's chances expect, for popular codes
(used by 5 or more) and the rest. It's kept after the codes are deleted, and reset with the bet record.
The page shows money in and out this month and in all, by month and by code size, a monthly limit you set
yourself (it warns, it doesn't block), and whether SportyBet's chances came true across all settled legs. The bet
record is kept even after deleting codes or clearing data.
**Bankroll Manager & Kelly Sizing.** Set your total betting fund (bankroll) and Kelly fraction (Quarter / Half / Full)
on the Results page. Once set, the app shows exact cash stake amounts on the Value Singles scanner and a Kelly stake
recommendation on each code review, based on the code's estimated edge and your bankroll. Quarter-Kelly is the default
(and safest) fraction — it limits drawdown while still following the optimal sizing signal.
**Closing Line Value (CLV) Tracker.** The Results page computes how your placed odds compare to the closing odds
SportyBet settled at (the last odds in the history before kick-off). Placing at higher odds than closing means you beat the closing price — positive CLV (+CLV) is strong **evidence of price quality**, though not conclusive proof of long-term profitability on its own. The tracker shows: bets analysed, how many beat the closing line, average weighted CLV %,
expected P&L (what your edge implied you should win), and realized P&L (what you actually won).
**Personal Calibration Engine & Significance Gate.** Overcomes the circular data trap (using SportyBet's probabilities to beat SportyBet)
by measuring your actual empirical win rate across settled legs by market family (1X2, Totals, BTTS, Corners, etc.).
Displays your empirical edge vs SportyBet's stated probability, a 95% Wilson score confidence interval, and statistical significance.
Until a sample reaches at least 50 bets in a market, the system warns against false precision.
**Accumulator Toxicity Scoring & Code Surgeon.** Evaluates multi-leg codes for compounded bookmaker margin (Grades A through F).
Calculates the exact break-even outperformance percentage required to overcome the house cut, and flags individual "toxic legs"
(market margin >9%) so you can trim or swap them.
**Account Longevity Shield.** Protects against bookmaker profiling and account restrictions: suggests rounded / jittered whole-number
stakes instead of telltale exact decimals, warns if your bet distribution becomes over-concentrated in a single market (>60%),
and alerts you to consider withdrawing profits when net return exceeds 50% of your starting bankroll.

**Choosing picks yourself.** Every list of picks has a box at the top of its first column that ticks the best pick
of every game in the list, and every recommended code (Leagues, the screener, Fixtures across codes, Best right now)
comes ticked so you can untick legs you don't want. A line under the list shows how many picks are ticked, their
total odds and chance, and updates as you tick. On Fixtures across codes, "Each fixture" lets you tick any pick any
code made, or start from the safest, most-chosen or common-ground pick on every fixture. Tick more than 50 picks (or
set "Picks per code") and they're made as several codes of near-equal size in one trip, up to 10 codes.
**Refreshing the league list.** "Refresh the league list from SportyBet" on Leagues fetches it again, so new
tournaments can be ticked; leagues that weren't there last time are marked new. "Find a league" filters the list.

## How picks are compared

Each result is described by four numbers: home and away goals (or bookings, or corners) in the first half and in the
second half. Full-time markets use the sums, half markets use one half, and markets like half-time/full-time use
both, so a first-half pick can be compared with a full-time one. Every pick wins, refunds or loses on each possible
result; pick A is "safer" than B when A does at least as well as B in every result.

Refund picks (draw no bet, home or away no bet, whole-number lines like Over 2 or Asian handicap -1) are handled
too. SportyBet's probability for these is the chance of winning if there's no refund; the app finds the refund
chance in the same game's prices (the draw, for draw no bet) and shows the chance of winning outright, the refund
chance, and a return that counts refunds.

Covered: results, double chance, no-bet markets, European and Asian handicaps, totals and team totals (half and
whole lines), exact goals, ranges, multigoals, goal bounds, excluded goals, odd/even, both teams to score, clean
sheets, win to nil, combos, correct scores and multiscores, "result or over/BTTS/clean sheet", and the first-half,
second-half and half-time/full-time versions of these; for bookings and corners the full-time and first-half
totals, team totals, results, handicaps, exact counts and ranges.
Also covered, each as its own family on a full-match and a first-half grid: shots, shots on target, fouls, offsides,
goal kicks, throw-ins, tackles, and posts and crossbars. On the Arsenal v Leeds test file that's 414 of 1,347 market
lines, every one consistent with SportyBet's own prices.
Early-payout 1X2 picks ("1X2 - 2UP", "1X2 - 1UP"), common in Code Hub codes, are paid as a win once the team leads by
2 (or 1) goals, however the game ends. The final score can't tell whether that happened, but it bounds it: the pick
surely wins when its team wins, and can win otherwise only if the team scored at least that many goals. The app keeps
both sets and every comparison respects them: "Home or Over 2.5" is safer than 2UP Home, while 1X2 Home is riskier.
"1X2 - Never Down" and "Early Goals" aren't modelled.
Not compared (listed under "Other markets" instead): player markets, timing and order markets (first goal, minute
ranges, "to lead at any time"), and booking points. Quarter lines (x.25, x.75) aren't modelled; SportyBet's data
didn't include any.

## Odds zones

| Zone | Odds | Typical picks |
|---|---|---|
| Very short | under 1.10 | near-certain in the bookmaker's view; pays almost nothing |
| Lower risk | 1.10 to 1.49 | double chance, big favourite to win, over 1.5, under 3.5, draw no bet on a favourite |
| Medium | 1.50 to 1.99 | win in an even game, both teams to score, over / under 2.5 |
| Higher risk | 2.00 and up | draw, correct score, over 3.5, underdog to win |

## Higher odds, same safety

For any pick, odds times chance is its return, and SportyBet keeps every return below 1. For legs on different games
the returns multiply, so

```
chance of the code = (product of the legs' returns) / total odds
```

At a given total odds, the chance depends only on how much margin the legs pile up. So the safest way to reach some
odds is few legs with small margins, and the costliest is many near-certain legs: on the Arsenal v Leeds prices, picks
under 1.05 give up almost as much in margin as they add in odds, while picks from 1.50 to 2.00 add about seven times
as much. That's what "highest chance for these odds" searches for (`analysis/target.py`). No pick is both long odds
and likely; this finds the best trade there is. Refund picks are left out of that search.

A zone describes how likely a pick is in the bookmaker's view, not whether it is good value. Every pick's
"return" (odds times probability) is below 1, because of the bookmaker's margin, and combining picks into one
code multiplies that margin: five lower-risk legs at 1.12 and 87% each give a code with about a 50% chance that
returns about 0.86 per 1 staked.

## Market Families & Non-Goal Markets

CodeMatch models and audits across all major SportyBet market families, not just match goals:
- **Handicap & Asian Handicap**: European 3-way handicap and 2-way Asian handicaps.
- **Corners**: Over/Under total corners, team corners, 1X2 corner winner, half-time corners.
- **Bookings & Cards**: Over/Under booking points and yellow/red cards, team bookings.
- **Both Teams to Score (GG/NG)**: Both teams to score Yes/No across full-time and halves.
- **Half-Time & Halves**: 1st/2nd half result, half-time totals, half-time/full-time combos.
- **Double Chance & Draw No Bet**: 1X, X2, 12, DNB, and early payout promo markets (1UP/2UP).
- **Match Stats**: Player fouls, offsides, shots on target, tackles, throw-ins.
- **Totals & Over/Under**: Full-time totals from 0.5 to 5.5+.

On the **Value Singles Scanner** (`/leagues/singles`), use the market family chips to filter singles by specific category (e.g. *Handicap*, *Corners*, *Bookings*, *GG/NG*). On **Where SportyBet Keeps Least** (`/leagues/margins`), build target odds accumulator slips optimized specifically within low-margin non-goal markets.

## Layout

Navigation, colours, type and page components are described in [DESIGN.md](DESIGN.md). Times are shown in UTC
(Ghana time) by default; the footer switch shows them in your device's time zone. The theme follows your device, or
can be pinned to light or dark with the button in the top bar.

```
start.bat / start.sh    one-click start (sets up on first run, opens the browser)
run.py                  starts the app
app/
  __init__.py           create_app(), template filters
  config.py             database path and upload limits
  db.py                 schema, upgrades from older databases (incl. v3.0 historical tables)
  store.py              saving and loading games, codes, price history, each game's priced picks
  sources/
    sportybet/          SportyBet parser, bridge v6 bookmarklet & console snippets, importer
    sportradar/         Sportradar GISMO stats parser (form, H2H, standings, match metadata)
    football_data/      football-data.co.uk CSV importer (12 leagues, gzip, idempotent)
    espn/               ESPN football boxscore & recent results importer
    basketball_data/    Basketball historical & ESPN boxscore/injury importer
  analysis/             pure computation, independent of the source
    devig.py            break-even 1/d, Proportional/Power/Shin de-vig, push-aware Kelly & sample-size checks
    reasoning.py        SportyBet-native reasoning engine, est_error gating, divergence guard & swaps
    markets.py          which scorelines each pick wins on
    alternatives.py     safer and riskier picks + pricing consistency check
    picks.py            odds zones, one pick per game, accumulator maths
    codes.py            booking-code review, same-game legs, Grade F -> B/A cure_code
    settle.py           pre-kickoff CLV, prob_shift_pp, t_stat, settlement & refund scoring
    record.py           recording shown picks and post-display CLV summaries
    compare.py          code similarity and clusters
    consensus.py        fixtures shared across codes, common-ground picks
    target.py           highest-chance code for target odds + compounded margin_pct totals
    parlay_builder.py   Target Odds & Round-Robin parlay builder with exact min/max return & EV%
    flow.py             unified candidate normalization & optimization flow
    bettypes.py         bet types for the screener, reliable chances, whole-market margins
    features.py         leak-free feature store + enriched Sportradar form/H2H/standings context
    elo.py              independent Elo ratings with home advantage and goal-diff K-factor
    dc_model.py         Dixon-Coles attack/defense model (time-decay, Empirical-Bayes, rest-day adj.)
    poisson.py          implied Dixon-Coles Poisson model + non-goal Shin/smart de-vigging
    basketball.py       basketball market masks & pricing
    basketball_model.py implied Gaussian model for basketball spreads & totals
    bb_rating.py        basketball offensive/defensive/pace rating model
    bb_elo.py           basketball Elo ratings & home advantage
    bb_backtest.py      basketball walk-forward chronological backtester with 20% holdout slice
    value.py            EV = p×O − 1 with Shin de-vig, est_error clearance (0.35x dampening) & Kelly caps
    acca.py             correlation-aware accumulator builder with contradiction detection
    backtest.py         walk-forward chronological backtester with 20% holdout slice (Brier, log-loss, ROI, t-stat)
  routes/               codes, leagues, games, results, imports, models, basketball, bridge, simple
  templates/            Jinja2 templates (Quant Workbench v7.0, Light & Dark modes)
  static/css/           styles (Quant Paper & Deep Slate light/dark tokens)
docs/images/            README/DESIGN visual banners, architecture infographics, and SVG palette cards
tests/                  pytest suite — 46 test modules, 304 tests
scripts/analyse_game.py look at one saved game from the command line
data/                   the database (not committed)
```

To use a different odds source later, add a folder next to `sources/sportybet/` that produces the same game and
code data; nothing in `analysis/` or the pages needs to change.
