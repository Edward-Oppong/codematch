# CodeMatch Design System & Architectural Specification

> **Current flow, December 2026.** The source of truth is [ARCHITECTURE.md](ARCHITECTURE.md). Games are decided only once their team stats are in. Each game gets one decision (the program shortlists, Groq takes one option or leaves the game out, and a swap is applied, never offered as a second set of odds). Value Singles is the full market list, reached from Today. Parts of this document describe the earlier layout.

<p align="center">
  <img src="docs/images/palette.svg" alt="CodeMatch Semantic Color System" width="100%" />
</p>

> **Design Philosophy:** CodeMatch is an honest quantitative auditor for sports betting accumulators and value singles. Its single mission is to strip away bookmaker marketing and reveal what a bet really costs: exact compounded house edge, joint probabilities, reasoned fair odds, and safer/better-odds alternatives. The visual language spends its boldness in one place — the **Chance Hero** on code reviews — while maintaining an institutional, distraction-free aesthetic: a calm pitch-green on chalk-white, tabular typography with right-aligned numbers, and visual hierarchy applied strictly to actionable decisions.

---

## 1. Information & Navigation Architecture

CodeMatch (`v7.0`) structures the entire pricing workflow around the **7-Step Quantitative Edge Pipeline** rendered at the top of core analytical views (`quant_pipeline` in `_macros.html`):

```mermaid
flowchart LR
    S1["1. Quote 1/d"] --> S2["2. Normalize\n(Shin / Power)"]
    S2 --> S3["3. Estimate\n(Poisson + Stats)"]
    S3 --> S4["4. Compute EV\n(p*d + push - 1)"]
    S4 --> S5["5. Clear Error\n(gap > est_error)"]
    S5 --> S6["6. Fractional Kelly\n(<= 5% match cap)"]
    S6 --> S7["7. Track CLV\n(n_req & t-stat)"]

    style S1 fill:#efece3,stroke:#184e45,stroke-width:1.5px,color:#161b1d
    style S2 fill:#efece3,stroke:#184e45,stroke-width:1.5px,color:#161b1d
    style S3 fill:#e3efec,stroke:#184e45,stroke-width:2px,color:#161b1d
    style S4 fill:#e3efec,stroke:#184e45,stroke-width:2px,color:#161b1d
    style S5 fill:#e3efec,stroke:#184e45,stroke-width:2px,color:#161b1d
    style S6 fill:#e3efec,stroke:#184e45,stroke-width:2px,color:#161b1d
    style S7 fill:#efece3,stroke:#184e45,stroke-width:1.5px,color:#161b1d
```

### Site Hierarchy & Routing Map

```mermaid
flowchart TD
    ROOT["CodeMatch Quant Shell (base.html)"]
    
    subgraph EDGE ["1. Everyday Edge"]
        E1["Today (/today)"]
        E2["Check a code (/check)"]
        E3["Build a slip (/build)"]
        E4["My results (/my-results)"]
    end

    subgraph LAB ["2. Pick by hand & Match Lab"]
        H1["FB Value Singles (/leagues/singles)"]
        H2["BB Value Singles (/basketball/singles)"]
        H3["Leagues & Screener (/leagues/ | /basketball/)"]
        H4["FB & BB Games & Steam (/games/ | /basketball/games)"]
    end

    subgraph AUDIT ["3. Margin & Slip Audit"]
        L1["Codes & Hub (/codes/ | /codes/hub)"]
        L2["Batch Code Surgeon (/codes/batch-surgeon)"]
        L3["Mixed FB + BB Slip (/codes/combo)"]
    end

    subgraph PROOF ["4. Proof & Bankroll"]
        T1["Bankroll, CLV & Sizing (/results/)"]
        T2["Import & Settings (/import/)"]
        T3["Full guide (/codes/guide)"]
        T4["Models & Backtest (/models/ | /basketball/models)"]
    end

    ROOT --> EDGE
    ROOT --> LAB
    ROOT --> AUDIT
    ROOT --> PROOF
```

### Quant Workbench Navigation Architecture
CodeMatch (`v7.0`) uses an institutional, persistent **Left Sidebar Navigation** (`aside.cm-sidebar`) labeled `Quant` and organized into 4 decision-oriented workspace groups (`1. Everyday Edge`, `2. Pick by hand & Match Lab`, `3. Margin & Slip Audit`, `4. Proof & Bankroll`):
- **Desktop ($\ge 900\text{px}$):** Fixed left rail grouping Everyday Edge routes (`Today`, `Check a code`, `Build a slip`, `My results`), Football/Basketball Singles & Leagues, Codes/Hub/Surgeon/Combo, and Bankroll/CLV/Import/Guide, plus integrated timezone and light/dark theme controls.
- **Mobile ($< 900\text{px}$):** Collapses into a sticky top bar with hamburger menu (`☰`), sliding out as an off-canvas drawer with backdrop.
- **Two-Tier Progressive Disclosure:** Every heavy scanner and workbench keeps only primary decision controls visible above the fold and folds secondary tuning knobs (min edge, confidence tiers, zone/sport filters) inside a native collapsible `.q-adv-drawer`.

---

## 2. Client-Side Bookmaker Bridge Architecture

To guarantee 100% privacy and circumvent anti-bot IP blocks without fragile server-side scraping proxies, CodeMatch utilizes a sandboxed browser bookmarklet bridge:

```mermaid
sequenceDiagram
    autonumber
    actor User as Bettor (Browser)
    participant UI as CodeMatch App (Local / Cloud)
    participant BM as CodeMatch Bookmarklet (Bridge)
    participant SB as SportyBet Live Web App
    participant DB as SQLite Storage (WAL Mode)

    subgraph Client ["Client Browser (SportyBet)"]
        SB["SportyBet Web + Sportradar Widget"]
    end
    User->>UI: Clicks "Fetch League / Game / Code"
    UI->>User: Opens SportyBet match/home tab & queues job
    User->>BM: Clicks "CodeMatch v6" on Bookmarks Bar
    BM->>SB: Reads live JSON markets + Sportradar ?T= token
    BM->>UI: Posts payload + sr_token (CORS/Origin check)
    UI->>BM: Auto-queues Sportradar form, H2H & standings
    BM->>UI: Streams Sportradar GISMO responses back
    UI->>DB: Saves markets, stats, overround & price history
    UI-->>User: Renders Reasoning, Balanced Singles & Cured Slips
```

---

## 3. Color Token System & Semantic Palette

All design tokens are defined on `:root` and automatically adapt between Light Mode (Chalk White) and Dark Mode (Night Pitch). Every combination passes **WCAG AA (4.5:1)** with primary reading text exceeding **WCAG AAA (7:1)**.

### Core Interface Tokens (v7.0 Quant Paper & Deep Slate)

| Token | Swatch | Light Hex | Dark Hex | Semantic Usage |
|---|:---:|---|---|---|
| `--paper` | ⬜ | `#f7f5ef` | `#0d1416` | Editorial warm paper / deep slate background canvas |
| `--surface` | ◽ | `#ffffff` | `#131d20` | Elevated `.q-box` cards, tables, forms, hero containers |
| `--surface-subtle` | ▫️ | `#efece3` | `#1a272b` | Recessed table headers, `.q-rule-banner`, `.q-ladder` cells, neutral telemetry |
| `--ink` | ⬛ | `#161b1d` | `#ece9df` | Primary typography (`>14:1` contrast) |
| `--ink-2` | ◾ | `#545d60` | `#9ba8a7` | Secondary labels, captions, neutral chips (`>5.8:1` AA) |
| `--rule` / `--rule-2` | ➖ | `#e2ddd0` / `#c9c2b2` | `#233237` / `#33474d` | Hairline structural borders and card outlines |
| `--accent` | 🟩 | `#184e45` | `#7ec8ba` | Brand deep pine accent, CTAs, active step & `✓` win indicators |
| `--accent-soft` | 🟢 | `#e3efec` | `#173432` | Active navigation, better-odds callout, hover tints |
| `--info` / `--info-bg` | 🟦 | `#1d4f82` / `#e7eff8` | `#7db4f0` / `#15283d` | Consensus / contextual info telemetry pill |
| `--sel` | 🟨 | `#f4e6d8` | `#352b22` | Selected market row highlight |
| `--low` / `--low-bg` | 🟩 | `#17694b` / `#dff1e9` | `#7cd4b0` / `#133529` | Lower-risk zone, clears-error / positive-EV indicators |
| `--med` / `--med-bg` | 🟧 | `#9a5416` / `#faeedc` | `#eab676` / `#362816` | Medium-risk / inside-error caution pills |
| `--high` / `--high-bg` | 🟥 | `#b0332a` / `#fae5e3` | `#f28b82` / `#3b1c1c` | Trap alerts, failed error gate, Grade D/F warnings, loss pills |

---

### Acca Toxicity Color Scale

<p align="center">
  <img src="docs/images/toxicity-grades.svg" alt="Acca Toxicity Color Scale and Grade F to B Cure" width="100%" />
</p>

The Toxicity Grade measures the compounded margin extracted by the bookmaker ($1 - \prod(1 - m_i)$):

| Grade | Margin Retained | Swatch | Badge Color (Light) | Badge Color (Dark) | Quantitative Meaning |
|:---:|:---:|:---:|---|---|---|
| **A** | $> 90\%$ | 🟢 | `#276c44` / `#e4f1e8` | `#7ed3a0` / `#1c3426` | **Elite / Ultra-Low Drag:** House margin $<10\%$. Sharp bettor standard. |
| **B** | $80\% - 90\%$ | 🟩 | `#2d8a56` / `#eaf5ee` | `#86dba6` / `#1e382b` | **Moderate Drag:** House margin $10\% - 20\%$. Acceptable 2–3 leg parlay. |
| **C** | $65\% - 80\%$ | 🟡 | `#b57a1e` / `#fef7e8` | `#e8b75c` / `#3a2f1b` | **High Drag:** House margin $20\% - 35\%$. Actionable candidates for Code Surgeon. |
| **D** | $45\% - 65\%$ | 🟠 | `#c24b2b` / `#fbeee9` | `#f58e7b` / `#42231c` | **Severe Drag:** House takes up to $55\%$ of wager value before kickoff. |
| **F** | $< 45\%$ | 🔴 | `#a33a2b` / `#f6e1dd` | `#f29a8c` / `#3d2420` | **Toxic:** House takes $>55\%$ margin. Severe negative expectation. |

---

### Odds Zone Palette

<p align="center">
  <img src="docs/images/odds-zones.svg" alt="CodeMatch Odds Zone Palette" width="100%" />
</p>

Odds zones provide an instant visual reference of implied probability and prevent single-odds clustering in Value Singles (`interleave_by_zone`):

| Zone | Odds Range | Implied Prob | Light Text / Bg | Dark Text / Bg | Description |
|---|:---:|:---:|---|---|---|
| **Very Short** | $< 1.10$ | $> 90.9\%$ | `#4a5650` / `none (border)` | `#a3aea8` / `none (border)` | Micro-yield, high tail risk |
| **Lower Risk** | $1.10 - 1.49$ | $67.1\% - 90.9\%$ | `#276c44` / `#e4f1e8` | `#7ed3a0` / `#1c3426` | Double chance, heavy favorites, Over 1.5 |
| **Medium** | $1.50 - 1.99$ | $50.3\% - 66.7\%$ | `#875709` / `#f7ecd6` | `#e8b75c` / `#3a2f1b` | Even-odds, BTTS, Draw No Bet |
| **Higher Risk**| $\ge 2.00$ | $< 50.0\%$ | `#a33a2b` / `#f6e1dd` | `#f29a8c` / `#3d2420` | Underdogs, outright draws, Asian lines |

---

### Settlement Status Badges

| Status | Badge Swatch | Color (Light) | Meaning |
|---|:---:|---|---|
| **Won** | 🟩 `✓ Won` | `#1f6b4a` / `#e2efe7` | Market criteria fulfilled in full-time/half-time scoreline |
| **Lost** | 🟥 `✗ Lost` | `#a33a2b` / `#f6e1dd` | Match score contradicted selection criteria |
| **Void / Push** | ⬜ `⚪ Void` | `#4a5650` / `#e8ece9` | Stake refunded (e.g. Draw No Bet on a draw, exact handicap push) |
| **Pending** | ⏳ `⏳ In Progress`| `#b57a1e` / `#fef7e8` | Match underway or waiting for final verified scoreline |

---

## 4. Visual Component Blueprints

### A. The 4-Step Pipeline Stepper
Renders at the top of every key page, providing orientation across the betting process:

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│  [✓ 1. Pick Leagues]  ───  [◉ 2. Hunt & Build]  ───  [3. Audit & Surgeon]  ───  [4. Track]  │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

### B. The Chance Hero & Probability Dot Grid
The focal point of every code audit (`/code/<CODE>`):

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│  1 in 315                            ● ● ○ ○ ○ ○ ○ ○ ○ ○   Total Odds:       18.42     │
│  chance this code wins (0.32%)       ○ ○ ○ ○ ○ ○ ○ ○ ○ ○   Back per 1:       0.68      │
│                                      ○ ○ ○ ○ ○ ○ ○ ○ ○ ○   SportyBet keeps:  32%       │
│                                      ○ ○ ○ ○ ○ ○ ○ ○ ○ ○   Acca Toxicity:    Grade C   │
└────────────────────────────────────────────────────────────────────────────────────────┘
```
*(Only green filled dots represent winning permutations; 3 green dots out of 1,000 visually shocks the bettor out of taking irrational 15-leg accumulators).*

### C. Sticky Floating Booking Dock
Appears automatically at the bottom viewport when one or more selections are ticked:

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│  📦 4 selections ticked  │  Total Odds: 4.85  │  Chance: 1 in 5 (20.6%)  │  [Make Code ⚡] │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

### D. Batch Code Surgeon Card
Surfaces before-and-after metrics in a single view:

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│  ⚡ Code: 40JGEB  │  Original: 6 Legs (Grade F)  ──→  Surgically Cured: 4 Legs (Grade B)│
│  Odds: 14.50 → 4.20  │  Win Chance: 2.1% → 23.8% (+1,033% boost)  │  [Dispatch Code ⚡] │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 5. Typography Specification

* **Primary Display Typeface:** `Bricolage Grotesque` (Weights: 600–800) — Editorial authority for page headlines and large quantitative callouts.
* **Editorial Serif Typeface:** `Newsreader` (Optical size italic & roman, 400–600) — Used for worked quantitative rule callouts (`.q-rule-banner`) and institutional subtitles.
* **Interface & Data Typeface:** `Plus Jakarta Sans` (Weights: 400–700) with `font-variant-numeric: tabular-nums` to guarantee odds, break-even probabilities, and error bands align cleanly down tables.
* **Type Scale:**
  - Hero Chance: `44px - 72px` (fluid clamp)
  - Page Title (`h1`): `34px` (desktop), `27px` (mobile)
  - Section Headings (`h2`): `21px`
  - Subheadings (`h3`): `16px`
  - Body Text: `15px` (line-height: `1.5`, max line length $\le 78$ characters)
  - Tabular & Figures: `14px`
  - Badges & Footers: `12px - 13px`
Right: a field of dots, one filled dot per expected win, out of 100 plays above 1% or out of 1 ÷ chance plays below it
(up to 1,000 dots). Below: total odds, what comes back on average per 1 staked, what SportyBet keeps, and fair odds, as
a figures strip. The filled dots pop in once when the page opens; that is the page's only automatic motion, and it's
skipped when the device asks for reduced motion.

## Components

| Component | Class | Where |
|---|---|---|
| Sidebar Shell | `aside.cm-sidebar` | persistent left navigation shell (`Quant` badge; 4 workspace groups) |
| 7-Step Quant Pipeline | `.quant-pipeline` | top of Value Singles, Game Inspector, Results & Models: steps 1–7 interactive highlight bar |
| Quant Grid & Boxes | `.q-grid`, `.q-box`, `.q-box-head` | multi-column institutional card grid across `codes`, `leagues`, `results`, `models`, `simple` |
| Pricing Ladder & Pick Strip | `.q-ladder`, `.pick-strip` | 4-to-5 column quantitative breakdown (`Quote 1/d`, `Norm Fair`, `Model ± Err`, `EV / Gap`, `Stake / Pass`) |
| Error Gate & Stake Pills | `.q-stake`, `.q-pass` | separates picks clearing estimation error (`0.8% stake`) from failed picks (`Pass`) |
| Two-Tier Filter Drawer | `.q-adv-drawer` | folds secondary edges, min-odds, zone, and market controls cleanly below main actions |
| Rule Callout & Sample Meter | `.q-rule-banner`, `.q-progress` | serif quantitative axioms and `n / n_required` sample-size progress bar |
| Mobile Top Bar | `.mobile-header` > `.mobile-toggle` | mobile viewports (<900px): top brand bar with off-canvas hamburger toggle |
| Floating Booking Dock | `.floating-dock` | docks to screen bottom when ≥1 leg is ticked: live stats & 1-click booking dispatch |
| Toxicity Badge | `.tox-badge` | Codes & Batch Surgeon: Grades A through F indicating compounded house margin |
| Figures strip | `.figures` > `.figure` | numbers in a row split by thin rules (not boxes): hero, results, raise-the-chance |
| Table | `table` inside `.scroll` | everywhere; `.stack` to restack on phones |
| Selected row | `tr.sel` | the pick being looked at |
| Kicked-off row | `tr.past` | greyed text |
| Running totals | `.acc` | league picks: "a code of this pick and all above" |
| Total row | `tr.total` | the short-code builder |
| Collapsible row | `details.fixture` | fixtures across codes, other markets |
| Tabs | `.tabs` | market families on a game page |
| Message | `.msg.ok` / `.msg.bad` | results of an action; bad ones say what went wrong |
| Zone badge | `.zone.z-<key>` | next to every pick |
| Bet chooser | `.bet-group` chips, `details.other-bets` with `.bet-find` | the screener's bet types by category; other markets searchable |
| Main goal row | `.row.goal` | the one tinted form row: "highest-chance selections for total odds of at least…" |
| Odds check | `.odds-check` | under a make-code button once the code is made: odds then → now, picks gone; arrows are neutral, since longer odds aren't better value |
| Fetch box | `details.snippet` | "Fetch with the CodeMatch button", live status while it runs, the console code folded underneath as a fallback |
| CodeMatch button | `.bookmark` | the draggable bookmark on Import |
| Start-here checklist | `ol.start` | empty Codes page; steps tick off as they're done |
| Best right now | `section.best` > `.best-grid` | top of Codes: best open codes by back per 1, best code built from shared fixtures; accent rule on the left |
| Add-codes tabs | `.add-codes` with `.tab` buttons | Code Hub and Paste codes in one box; the last tab used is remembered in the browser |
| Field grid | `.field-grid`, `.pair` | forms with several labelled fields; labels above inputs, wraps by width |
| Explanation fold | `details.explain` | long "how this works" text kept one click away so the tools stay near the top |
| Codes grid on phones | `table.codes` | each saved code as a small grid: figures three across, weakest leg and kick-offs below |
| Sparkline | `svg.spark` | a pick's odds over time, drawn as steps |
| Buttons | `button`, `.secondary`, `.danger`, `.link` | main action, other actions, deleting, small text actions |

Numbered markers are used only where the content really is a sequence: the button set-up steps, the console steps
and the start-here checklist.

On sportybet.com the bookmark shows a small dark box in the bottom-right corner (ink background, paper text) with its
progress ("3 of 20: Premier League") and the result, then removes itself.

## Wording

* Plain words: "chance" not "implied probability", "back per 1 staked" not "expected value", "SportyBet keeps" not
  "overround", "1 in 315" rather than "0.32%" for small chances.
* Every number from SportyBet is labelled as theirs. The app describes; it never tells you a pick is good.
* A chance SportyBet's data doesn't support reads "not given", never a guess. A code's chance is called an estimate.
* Buttons say what happens: "Prepare the fetch", "Fetch with the CodeMatch button", "Record the bet", "Delete ticked".
* Empty pages say what to do next; error messages say what went wrong and how to fix it.
* Odds to two decimals, chances as whole percentages (one decimal in tables), returns to three decimals.
* Times are written in UTC (Ghana time); the footer switch shows them in the device's own time zone instead.
