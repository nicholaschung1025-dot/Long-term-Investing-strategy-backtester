# Long-Term Strategy Backtester — Architecture & Domain Design Specification

> **文件狀態**：Approved (Architecture + Domain + UI/UX Design System Locked)  
> **後續階段**：架構、領域數學與 UI/UX 設計系統皆已核准定案，進入實作計畫（`writing-plans`）與開發階段。

---

## 1. Intent & Why

打造一款專為**美股與美國掛牌 ETF 長期投資人（10–30+ 年尺度）**設計的 **Local-first 互動式 Web 回測工具**。

一般短線／量化回測工具（或簡化的線上資產配置計算機）在長期投資場景常缺少關鍵真實性機制：
- 無法同時結合「真實定期現金流（Step-up DCA、回撤加碼、FIRE 提領）」與「規則式資產配置／擇時／動能輪動」。
- 將股息簡化為調整後收盤價黑箱計算，無法模擬 **股息預扣稅（0% / 15% / 30%）** 與 **DRIP 再投資 vs 現金池（Cash Pool）** 的真實稅後複利差異。
- 忽略通膨侵蝕、交易摩擦、TWR（策略本身報酬）與 XIRR（含資金進出之投資人資金加權報酬）的區別。
- 缺乏以**長期持有勝率**為核心的驗證工具（Rolling 3Y/5Y/10Y 分布、歷史股災拆解、Block Bootstrap Monte Carlo FIRE 存活率、參數敏感度掃描）。

本專案旨在於單機環境中提供毫秒級（或秒級完成多策略／壓力測試）的透明帳務級回測引擎與互動研究介面，且資料本機快取可離線重跑。

---

## 2. Project Size & Phasing

- **專案規模**：Full Multi-Module Project（純 Python 引擎核心 + 資料與快取層 + SQLite 持久化 + FastAPI API + React/TypeScript SPA）。
- **定案範圍**：後端運算引擎、Strategy Tree AST 契約、真實性模擬數學不變量（Invariants）、資料源與快取機制、SQLite Schema、REST API 邊界、驗證策略與 Section 5.8 UI/UX Design System。

---

## 3. Goals, Non-Goals & Anti-Goals

### Goals
1. **嚴謹美股／US ETF（純 USD）日線回測**：支援跨度 20–30+ 年的日線模擬，預設 `next_open` 成交避免 look-ahead bias。
2. **統一 Strategy Tree AST**：以單一可序列化 JSON 樹結構統一表達靜態配置、均線濾網、Dual Momentum 排序輪動與複合條件樹，附帶 6 套一鍵預設範本與 JSON 匯入／匯出。
3. **完整長期投資真實性機制**：Lump Sum + Step-up / Drawdown-boost DCA + FIRE 提領、真實除息流與預扣稅（DRIP / Cash Pool）、手續費與滑價、歷史 CPI / 固定通膨實質報酬、現金生息選項。
4. **全套 5 大分析與壓力測試模組**：核心指標與可匯出帳本、多策略＋Benchmark 同場對比、Rolling Returns 與歷史股災拆解、Block Bootstrap Monte Carlo FIRE 模擬、Parameter Sensitivity Sweep。
5. **Local-First 持久化**：本機 Parquet 行情快取（支援離線重跑與 CSV 補入）+ SQLite 策略庫／比較組合／回測快照管理。

### Non-Goals (MVP)
- 多用戶帳號系統、登入驗證、雲端 SaaS 部署或分享連結托管。
- 非美股市場（台股、港股、歐股等）與多幣別歷史匯率換算（`FX = USD only`）。
- 基本面財報選股（P/E、ROE、FCF）或含已下市個股之無存活者偏差個股資料庫（MVP 定位於 ETF 與主要美股）。
- 資本利得稅（Capital Gains Tax）與 FIFO/LIFO 稅批追蹤（Tax-lot accounting）。
- 日內（Intraday）資料、放空（Short selling）、槓桿／融資（Margin）；引擎嚴格為 **Long-only，目標權重總和恆為 1.0（未配置部分自動歸入 `CASH`）**。

### Anti-Goals
- 任何隱性的 look-ahead bias（例如用當日收盤計算訊號卻以當日開盤價成交，或預設用當日收盤無條件偷看未來）。
- 在存在 DCA 或提領現金流時，將 TWR 與 XIRR 混用或標示不清。
- 當多標的上市日不一致時，靜默截斷或用零填充扭曲未上市期間績效而不通知使用者。
- 每次微調參數就重複向 Yahoo Finance 下載相同歷史資料。

---

## 4. Approaches Considered & Selected Architecture

### 方案比較與決策
| 方案 | 說明 | 取捨與結果 |
|---|---|---|
| **方案 A（Selected）**：Python FastAPI + NumPy/Pandas + React/TypeScript (Vite) | Python (`uv`) 負責資料抓取、Parquet 快取、SQLite 與向量化回測／Monte Carlo／Sweep；React + TS 負責視覺化 Strategy Tree 與互動圖表。Production 模式由 FastAPI 託管 Vite 靜態建置檔於單一本機 port。 | **採用**。數值運算效能高、財務邏輯易以 `pytest` 獨立驗證、`yfinance`/FRED 生態最成熟，且對後續客製 UI 設計零框架限制。代價為維護 Python + Node.js 兩套工具鏈。 |
| **方案 B（Rejected）**：純 Python 全端（Streamlit / NiceGUI / Dash） | 單一 Python 工具鏈包辦邏輯與前端畫面。 | **放棄**。巢狀視覺化條件樹（IF/ELSE + Filter/Rank + Weight）與高互動圖表在純 Python UI 框架中狀態維護困難，會限制後續 UI 設計。 |
| **方案 C（Rejected）**：純 TypeScript 全端（Next.js + Node.js） | 前後端共用 TS 型別，`yahoo-finance2` 抓資料。 | **放棄**。缺乏 NumPy/Pandas 數值效能與科學計算生態，Monte Carlo / XIRR / Sweep 效能與穩定度較弱，且 JS 非官方 Yahoo 拆股／配息處理不如 `yfinance` 成熟。 |

### 系統模組邊界（Module Boundaries）
```text
d:\Long term backtester\
├── backend/
│   ├── engine/          # 純 Python/NumPy/Pandas 回測與分析核心（零 FastAPI / SQLite 依賴）
│   │   ├── ast.py       # Strategy Tree Pydantic 模型、驗證與範本定義
│   │   ├── indicators.py# SMA, EMA, CumReturn, RSI, Drawdown, Volatility
│   │   ├── simulator.py # 日線撮合、現金流、除息、預扣稅、成本、通膨與帳本產生
│   │   ├── metrics.py   # TWR, XIRR, MDD/Underwater, Sharpe, Sortino, Calmar, Ulcer
│   │   ├── analytics.py # Rolling Returns, Calendar Matrix, Crisis Breakdown
│   │   ├── montecarlo.py# Block Bootstrap Monte Carlo & FIRE 存活率模擬
│   │   └── sweep.py     # 1D/2D 參數網格敏感度掃描
│   ├── data/            # DataProvider 介面 (YFinance, FRED, CSV)、Parquet 快取與日期對齊
│   ├── storage/         # SQLite DAO (strategies, comparison_sets, backtest_runs, market_cache_meta)
│   └── api/             # FastAPI REST 路由、DTO 驗證與靜態前端託管
├── frontend/            # React + TypeScript + Vite（English UI；視覺細節待 UI 討論定案）
├── data_cache/          # 本機資料目錄（Parquet 快取 + backtester.db，應加入 .gitignore）
│   └── bundled/         # 內建離線 fallback 歷史 CPI / 3M T-Bill CSV 快照
└── tests/               # pytest 財務數學與引擎不變量測試
```

**運行模式**：
- **Dev mode**：FastAPI (`127.0.0.1:8000`) + Vite dev server (`127.0.0.1:5173`, proxy `/api` → `:8000`)。
- **Local app mode**：建置 `frontend/dist` 後由 FastAPI single-process 託管於 `http://127.0.0.1:8000`，支援啟動後自動開啟瀏覽器。

---

## 5. Domain Specification & Mathematical Invariants

### 5.1 Strategy Tree AST
所有策略在底層皆為一棵純 JSON-serializable 的 **Strategy Tree**。任意節點在給定交易日 $t$ 求值後，回傳標準化目標權重字典 `dict[str, float]`（key 為美股 ticker 大寫字串或 `"CASH"`，值 $\ge 0$ 且總和精確為 `1.0`）。

#### 節點型別
> 所有節點皆支援選填 `id: string`（未提供時由 AST validator 自動生成穩定路徑 ID 或 UUID），供 Parameter Sensitivity Sweep 與 UI 精準定址。

1. **`AssetNode`**
   ```json
   { "id": "node-1", "type": "asset", "symbol": "VTI" }
   ```
   - `symbol` 為合法美股／ETF ticker（自動正規化為大寫）或保留字 `"CASH"`。求值回傳 `{symbol: 1.0}`。

2. **`WeightNode`**
   ```json
   {
     "id": "node-2",
     "type": "weight",
     "method": "equal" | "specified" | "inverse_vol",
     "lookback_days": 63,
     "weights": [0.6, 0.4],
     "children": [StrategyNode, ...]
   }
   ```
   - `children` 不可為空。
   - `equal`：每個 child 均分 $1 / N$ 權重。
   - `specified`：`weights` 長度必須等於 `children` 長度，每個值 $\ge 0$。若 $\sum w_i > 1.0 + 10^{-6}$ 驗證失敗拒絕執行；若 $\sum w_i < 1.0$，剩餘權重 `1.0 - sum(weights)` 自動配置給 `"CASH"`（防呆，避免隱性槓桿或誤算）。
   - `inverse_vol`：
     - **[Agent/Builder Call] 複合子樹波動率求值**：先以交易日 $t$ 展開各 child 子樹所得之當前目標權重（可視為當下配置籃子），以其固定權重合成過去 `lookback_days` 交易日之日報酬序列，計算年化實現波動率 $\sigma_i = \text{std}(r_{i, t-L+1..t}) \times \sqrt{252}$（不對子樹做額外 `lookback_days` 層層回溯重演，故 warmup 不會疊加，僅取 `max(child_warmup, lookback_days)`）。
     - 若某 child 為 `"CASH"` 或 $\sigma_i \le 10^{-8}$（零波動資產），不允許除以零：若所有 children 皆零波動則退化為 `equal`；若部分資產有波動、部分為 `"CASH"`，AST 驗證階段提示改用外層 `Weight(specified)` 決定現金比例，若執行期遇到仍採 `epsilon = 1e-4` 截斷防止崩潰。
   - 若多條分支展開後出現相同 ticker，權重**相加合併**。

3. **`IfElseNode`**
   ```json
   {
     "id": "node-3",
     "type": "if_else",
     "combinator": "AND" | "OR",
     "conditions": [Condition, ...],
     "then_branch": StrategyNode,
     "else_branch": StrategyNode
   }
   ```
   - `conditions` 至少 1 條。
   - `Condition`：`{ "left": Operand, "operator": ">" | ">=" | "<" | "<=", "right": Operand }`。
   - `Operand`：
     - `{ "kind": "constant", "value": float }`
     - `{ "kind": "indicator", "symbol": string, "indicator": IndicatorType, "window": int | null }`

4. **`FilterRankNode`**
   ```json
   {
     "id": "node-4",
     "type": "filter_rank",
     "metric": "cum_return" | "volatility" | "rsi" | "drawdown",
     "window": 252,
     "select": "top" | "bottom",
     "count": 1,
     "weight_method": "equal" | "inverse_vol",
     "vol_lookback_days": 63,
     "candidates": [StrategyNode, ...]
   }
   ```
   - MVP 中 `candidates` 限制為 `AssetNode`（含 `"CASH"`），AST schema 驗證時檢查；`1 <= count <= len(candidates)`。
   - 依 `metric(window)` 對所有 candidates 排序（`top` 由大到小、`bottom` 由小到大；平手時依 `candidates` 原始順序穩定排序），取前 `count` 檔，再依 `weight_method` 分配權重。

#### `"CASH"` 合成指標序列與指標精確定義（全部基於 **Total-Return Adjusted Close**）
- **[Agent/Builder Call] `"CASH"` 虛擬價格序列**：當 `"CASH"` 出現於 `IfElse` 指標運算元或 `FilterRank.candidates` 時，依當時的 `cash_yield_mode` 合成日頻總報酬指數（起始值 `1.0`：`zero` 模式為常數 `1.0`；`tbill` 模式為 FRED 3M T-Bill 日複利累積指數），確保可統一計算 `cum_return`、`volatility` 與 `drawdown`。
- 使用總報酬調整價（含股息與拆股還原）計算指標，避免除息跳空或股票分割觸發假訊號：
  - `price`：Total-Return Adjusted Close（`adj_close[t]`）。
  - `sma(n)`：過去 `n` 個交易日 `adj_close` 之算術平均。
  - `ema(n)`：Pandas `ewm(span=n, adjust=False).mean()`。
  - `cum_return(n)`：`adj_close[t] / adj_close[t - n] - 1.0`（回傳小數如 `0.15` 代表 `+15%`）。
  - `rsi(n)`：Wilder's RSI（`ewm(alpha=1/n, adjust=False)` 平滑漲跌幅，預設 `n=14`），值域 `[0, 100]`。**[Agent/Builder Call] 邊界定義**：若 `avg_loss == 0` 且 `avg_gain > 0` 回傳 `100.0`；若 `avg_gain == 0` 且 `avg_loss == 0`（如零息現金持平序列）回傳 `50.0`。
  - `drawdown(n?)`：若指定 `n`，為 `adj_close[t] / max(adj_close[t-n+1..t]) - 1.0`；若 `n` 為 `null`，**[Agent/Builder Call]** 固定自 **`effective_start_date`** 起算之累積高點回撤 `adj_close[t] / expanding_max(adj_close[effective_start_date..t]) - 1.0`（於 `effective_start_date` 為 `0.0`），確保回測結果完全可重現，不隨本機快取起始日或 warmup 長度變動而改變（若需歷史滾動高點回撤，可傳入 `window=252` 等明確天數）。值域 `<= 0`（如 `-0.20` 代表回撤 `-20%`）。
  - `volatility(n)`：過去 `n` 個交易日日簡單報酬 `pct_change()` 的樣本標準差（`ddof=1`）$\times \sqrt{252}$（小數如 `0.18` 代表年化波動率 `18%`）。

#### 內建 6 套一鍵範本（Built-in Presets）
1. **Classic 60/40**：`Weight(specified, [0.6, 0.4], [VTI, BND])`，季再平衡，Lump Sum。
2. **All-Weather Portfolio**：`Weight(specified, [0.30, 0.40, 0.15, 0.075, 0.075], [VTI, TLT, IEF, GLD, DBC])`，年再平衡。
3. **SPY 200MA Trend Filter**：`IfElse(SPY price > SPY sma(200), then=SPY, else=SHY)`，月度訊號檢查。
4. **Dual Momentum (GEM)**：`IfElse(SPY cum_return(252) > SHY cum_return(252), then=FilterRank(top 1 of [SPY, VXUS] by cum_return(252)), else=BND)`，月度訊號檢查。
5. **Buy-the-Dip Step-up DCA**：`Weight(specified, [0.7, 0.3], [VOO, QQQ])`，每月 DCA + 年度 +5% Step-up + 回撤達 `-10% -> +25%`、`-20% -> +50%` 加碼。
6. **FIRE 4% Rule**：`Weight(specified, [0.75, 0.25], [VTI, BND])`，初始資金 `$1,000,000`，每年通膨調整 `4%` 提領（按月發放），歷史 CPI 平減。

---

### 5.2 Execution, Pricing & Alignment Invariants

#### 雙軌價格模型（Dual-Series Price Model）
為同時確保「技術指標不失真」與「配息現金流／預扣稅／DRIP 可精確記帳」，每個交易日 $t$ 的標的資料必須分離保存兩軌：
1. **Signal Series**：`adj_close`（同時調整拆股與股息再投資之總報酬價格，用於所有指標計算與 `FilterRank` / `IfElse` 判斷）。
2. **Accounting Series**：
   - `open`, `close`：**僅還原拆股（Split-Adjusted）但未扣除股息**之原始交易價（`yfinance` with `auto_adjust=False, actions=True` 提供之 `Open`/`Close` 已是 split-adjusted）。
   - `dividend`：**僅還原拆股（Split-Adjusted）**之每股現金股息（於除息日 `ex_date` 非零）。
   - *不變量驗證*：對無稅、DRIP 免手續費的單一標的 Buy-and-Hold 進行回測，其權益曲線與直接持有 `adj_close` 的累積報酬誤差必須小於 `0.5%`（差異僅來自除息日買入價差或零星時間差；若 `yfinance` 的 `Adj Close` 採收盤再投資，當用 `close` 做 `same_close` DRIP 時應極度趨近 `adj_close`）。

#### 成交時點（Execution Timing）
- **`next_open`（預設，防未來函數）**：
  - 於交易日 $T$ 收盤後（使用截至 $T$ 日之 `adj_close`）評估策略樹、計算再平衡權重、判斷 DCA 回撤加碼等級。
  - 若需執行買賣、DCA 投入、或定期提領，於交易日 $T+1$ 之 `open` 價格成交。
  - 例外：第 0 天（`start_date`）之初始資金投入於第 0 天 `open` 建倉（使用截至 $T_0$ 前一交易日已完結之 warmup 指標求目標權重，確保不偷看 $T_0$ 收盤）。
- **`same_close`（可選，對標簡易日頻工具）**：
  - 於交易日 $T$ 收盤計算訊號並立即以 $T$ 日 `close` 成交。

#### 零股與整股（Share Granularity）
- **`fractional`（預設）**：股數以浮點精度持有（`shares = amount / fill_price`）。
- **`integer`（可選）**：買入股數無條件捨去至整數（`math.floor`），無法買滿 1 股的餘額保留於 `"CASH"` 帳戶。

#### Warmup 與多標的日期對齊（Alignment）
- 系統自動掃描整個策略樹（含 `IfElse` 條件指標、`FilterRank`、反波動率 `lookback_days`）、Benchmark 標的與 Drawdown 參考標的，計算所需最大前置天數 `max_warmup_days`（例如 `SMA(200)` 需 200 個交易日；`cum_return(252)` 需 252 個交易日）。
- 下載資料時會自使用者指定 `start_date` 往前多抓 `max_warmup_days + 30` 個交易日曆作為 warmup buffer。
- 計算所有標的之交集起始日與結束日：
  - `effective_start_date = max(requested_start_date, max(ticker_first_valid_date_after_warmup))`
  - `effective_end_date = min(requested_end_date, min(ticker_last_valid_date))`
  - 若 `effective_start_date > requested_start_date` 或 `effective_end_date < requested_end_date`，回傳結果必須附帶明確的 `alignment_notice`（指出實際區間與哪幾檔標的受限），絕不靜默省略或填充未上市前價格。

#### 再平衡與訊號觸發規則（Rebalancing & Signal Evaluation）
支援兩種正交機制組合：
1. **Signal Evaluation Frequency**（針對含 `IfElse` / `FilterRank` / `inverse_vol` 等動態節點之策略）：`daily` | `weekly`（每週最後交易日）| `monthly`（每月最後交易日）。
   - **[Agent/Builder Call] `min_trade_threshold` 與參考權重狀態機**：
     - 比較對象為**上次實際執行的目標權重** `last_executed_target_weights`（非前一個檢查日），避免連續微調（如 `inverse_vol` 每日變動 0.1%）永不觸發或過度換手。
     - 差異指標為單邊換手率（one-way turnover）：`0.5 * sum(|w_new[s] - w_old[s]| for s in union_symbols)`。
     - 僅當單邊換手率 `>= min_trade_threshold`（預設 `0.005` = 0.5%，可設 `0`）時，認定為 `SIGNAL_SWITCH`，更新 `last_executed_target_weights` 並觸發**全組合依新目標權重調倉**。
2. **Portfolio Rebalance**：
   - **Calendar Rebalance**：`none` | `monthly` | `quarterly` | `semi_annual` | `annual`（於該週期最後一個交易日收盤檢查，依 execution timing 成交；若當日同時已觸發 `SIGNAL_SWITCH` 調倉則合併為同一筆調倉事件，不重複交易）。
   - **Drift-band Rebalance**：可選 `drift_threshold`（如 `0.05` = 任一持倉當前收盤權重與 `last_executed_target_weights` 之絕對偏差 $\ge 5\%$ 時觸發全組合再平衡）。**[Agent/Builder Call] 檢查頻率**：`drift_threshold` 於**每個交易日收盤後**檢查，使其不受限於 `weekly` / `monthly` 週期訊號。
   - **Single-day Ordering**：於同一交易日 $t$ 的作業順序固定為：
     1. 結算前一日隔夜 `"CASH"` 利息（若啟用 T-Bill 生息）。
     2. 處理 $t$ 日開盤之掛單成交（來自 $t-1$ 日收盤決策之再平衡 / DCA / 提領，若為 `next_open` 模式）。
     3. 處理 $t$ 日除息事件（依 $t$ 日開盤持股計算配息與預扣稅，依 DRIP 或 Cash Pool 記帳）。
     4. 以 $t$ 日收盤價結算當日組合總淨值（NAV）、持股權重與紀錄日淨值快照。
     5. 若為 `same_close` 模式，於此處執行當日決策並立即成交後重算收盤 NAV；若為 `next_open` 模式，於 $t$ 日收盤後評估明日開盤須執行之決策（若 $t$ 為最後一日則不再產生明日掛單）。

---

### 5.3 Cashflows, Dividends, Friction, Cash Yield & Inflation

#### 初始資金與定期定額（DCA）
- `initial_capital >= 0`（USD，可為 `0` 純靠 DCA 起步）。
- **DCA 排程與觸發日曆**：
  - `frequency`: `none` | `weekly` | `biweekly` | `monthly` | `quarterly` | `annual`，`base_amount > 0`。
  - **[Agent/Builder Call] 觸發交易日與跨期邊界**：
    - `monthly` / `quarterly` / `annual`：於每個自然月／季／年的**第一個交易日**執行成交（在預設 `next_open` 模式下，於前一交易日收盤後即上一個週期最後交易日評估 Drawdown Boost 與金額，並於新週期首個交易日開盤買入；首月起始日 $T_0$ 預設 `dca_on_start_date = true`，使用 $T_0$ 前 warmup 評估回撤並於 $T_0$ 開盤買入，確保 $N$ 個月回測精確包含 $N$ 筆投入且最後一期不會因最後一日無明日掛單而漏單）。
    - `weekly`：每週第一個交易日（於上週最後交易日收盤評估）。
    - `biweekly`：自 `effective_start_date` 起每 10 個交易日執行。
- **Step-up 遞增機制**（**[Agent/Builder Call]**：採「自 `effective_start_date` 起每滿 12 個月／週年日複利跳階」，確保任何月份起算都有對稱的第一年基期）：
  - `none`：固定 `base_amount`。
  - `fixed_pct`：`amount(year_k) = base_amount * (1 + step_up_rate) ** year_k`（`year_k` 從 0 起算）。
  - `cpi`：`amount(t) = base_amount * (CPI(t) / CPI(start_date))`（隨美國 CPI 購買力等比例上調，保證實質投入金額不縮水）。
- **條件式回撤加碼（Drawdown Boost DCA）**：
  - 可設定多組遞增門檻，例如：`[{ threshold: -0.10, boost_pct: 0.25 }, { threshold: -0.20, boost_pct: 0.50 }]`。
  - 判斷對象可選：`portfolio`（**[Agent/Builder Call]**：採目前回測組合之 **TWR 淨值曲線**回撤，避免高比例 DCA 或 `initial_capital = 0` 時外部新資金掩蓋市場下跌而永不觸發加碼）或指定 `reference_symbol`（如 `SPY`）。
  - 規則：於該 DCA 決策日，依當下最新回撤匹配最深的一檔門檻（非累加），當期 DCA 金額 $= \text{step\_up\_amount} \times (1 + \text{boost\_pct})$。
- **DCA 資金投向與雙現金子帳本**：
  - **[Agent/Builder Call] 雙現金子帳本設計**：`PortfolioState` 分別追蹤 `strategic_cash`（策略樹明確配置給 `"CASH"` 的防禦／保留部位）與 `unallocated_cash_pool`（由 `cash_pool` 股息或 `integer` 整股零頭累積的待配置現金）。
  - **[Agent/Builder Call] DCA 買入比例**：於 DCA 執行日，將「當期 DCA 投入金額 + `unallocated_cash_pool`」一併按當前 `target_weights` 比例買入各標的（其中 `"CASH"` 比例進入 `strategic_cash`，其餘比例買入風險資產），**不動用既有的 `strategic_cash`**（除非當日同時觸發 Rebalance），亦不於非再平衡日自動補買低配資產，以維持 `Calendar Rebalance = none` 的語意純淨。

#### 定期提領（FIRE Withdrawals）
- `frequency`: `none` | `monthly` | `quarterly` | `annual`。**[Agent/Builder Call]**：同 DCA 觸發日曆，於每個週期首個交易日開盤執行提領（`next_open` 模式下於前一交易日收盤依當時淨值結算提領額）。
- **提領模式（輸入皆為年化基準）**：
  - **[Agent/Builder Call] 年化輸入與期數除數**：`fixed_amount`（如 `$40,000 / year`）與 `percent_of_portfolio`（如 `4.0% / year`）在設定 Schema 中**一律輸入年化數值**，引擎依提領頻率自動換算單期金額／比例（`monthly: / 12`、`quarterly: / 4`、`annual: / 1`），與 Preset 6「每年 4% 按月發放」保持一致。
  - `fixed_amount`：基礎年度金額；可勾選 `cpi_adjusted: bool`（若開啟，依 `CPI(t) / CPI(start_date)` 或固定通膨率逐期調高名目提領額，實現真實 4% Rule 實質購買力不變）。
  - `percent_of_portfolio`：每期提領當時組合淨值之 `(annual_rate / periods_per_year)`。
- **變現順序**：優先扣除 `unallocated_cash_pool`，再扣除 `strategic_cash`；不足部分按當前各持倉市值比例賣出（Pro-rata liquidation），並計入對應手續費與滑價，確保賣出後所得實收現金足以支付目標提領額（若總資產已低於應提領額，則全數清倉歸零，紀錄 `depleted_date` 與各期 `shortfall_amount`，後續不再轉為負資產）。
- *設定防護*：MVP 允許同時存在累積期（如前 10 年）與提領期，或單一階段設定；若同時設定同頻率 DCA 與 Withdrawal，Schema 允許但提示現金流抵銷效果（**[Agent/Builder Call]**：提供可選 `dca.start_date` / `dca.end_date` 與 `withdrawal.start_date` / `withdrawal.end_date` 支援「先存 15 年、後領 15 年」完整人生週期模擬）。

#### 股息與預扣稅（Dividends & Withholding Tax）
- 於除息日 $t$：
  - `gross_dividend = shares_at_open * dividend_per_share`
  - `withholding_tax = gross_dividend * dividend_tax_rate`（支援預設選項 `0%`、`15%`、`30%` 或自訂 `0%–50%`）
  - `net_dividend = gross_dividend - withholding_tax`
- **分配模式**：
  - `drip`（預設）：於除息日 $t$ 收盤價（或設定的再投資價格）將 `net_dividend` 自動買回同一標的，可獨立設定 `drip_commission_free: bool`（預設 `true`，符合美股券商免費 DRIP 常態；若設 `false` 則套用一般買入手續費與滑價）。若為 `integer` 股數模式，無法買足 1 股的零頭留入 `unallocated_cash_pool`。
  - `cash_pool`：`net_dividend` 直接存入 `unallocated_cash_pool`，待下次再平衡或 DCA 時依目標權重配置。

#### 交易摩擦成本（Transaction Costs & Slippage）
對每一筆主動買入／賣出交易（不含免費 DRIP，除非關閉免手續費）：
- 雙向成交金額 `notional = abs(delta_shares) * raw_price`
- 滑價影響成交價：買入 `fill_price = raw_price * (1 + slippage_bps / 10000)`；賣出 `fill_price = raw_price * (1 - slippage_bps / 10000)`（預設 `slippage_bps = 5`）。
- 手續費：`fee = commission_flat + notional * (commission_bps / 10000)`（預設 `commission_flat = 0.0`, `commission_bps = 0.0`）。
- 若手續費使買入現金不足，買入股數自動略微縮減以維持 `"CASH" >= 0` 不變量。

#### 現金生息（`CASH` Yield）
- `cash_yield_mode`: `"zero"`（0%）或 `"tbill"`（預設可選，依 FRED `DTB3` 3 個月美國國庫券年化殖利率按日複利計息：每日開盤前計入 `cash * ((1 + r_tbill)**(1/252) - 1)`，或採簡單日息 `cash * r_tbill / 252`）。

#### 通膨與實質報酬（Inflation & Real Returns）
- `inflation_mode`:
  - `"historical_cpi"`：使用 FRED `CPIAUCSL` 月度指數，對日線交易日進行線性內插（最後已知 CPI 後若回測日期尚未公佈最新月報，採前向平滑推估），標準化為 $I(t_0) = 1.0$。
  - `"fixed_rate"`：使用固定年通膨率 $r_{\text{inf}}$（如 `2.5%`），$I(t) = (1 + r_{\text{inf}})^{(t - t_0)/365.25}$。
  - `"none"`：$I(t) = 1.0$。
- 每日實質淨值 $\text{NAV}_{\text{real}}(t) = \text{NAV}_{\text{nominal}}(t) / I(t)$；所有外部現金流（DCA 與提領）計算實質 XIRR 時亦以當日 $I(t)$ 折算為 $t_0$ 期購買力幣值。

---

### 5.4 Analytics, Comparisons & Stress Testing

#### 1. 核心長期績效與帳本
- **資金規模統計**：期末淨值（名目／實質）、累計投入本金、累計提領總額、總淨獲利、總配息毛額／預扣稅／淨額、總手續費與滑價、年化換手率（Annualized Turnover）。
- **Time-Weighted Return (TWR)**（衡量策略本身投資能力，剔除外部 DCA／提領影響）：
  - 每日次期間報酬 $r_t = \frac{\text{NAV}_t}{\text{NAV}_{t-1} + \text{NetExternalCashFlow}_t} - 1$（外部現金流於 $t$ 日開盤投入故置於分母期初；若於盤末進出則置於分子減項）。
  - **[Agent/Builder Call] 零本金起始與破產歸零後之指標統計區間**：
    - 若 `initial_capital = 0` 且於 $t_{\text{first}} > t_0$ 才有首筆 DCA 投入，TWR 序列與所有風險指標自 $t_{\text{first}}$ 起算。
    - 若 FIRE 提領觸發 `depleted_date`（`NAV = 0`），當期報酬計算截斷至歸零當日（當日 $r_t = -1.0$），其後連續 `NAV = 0` 期間（直到期末或下一筆 DCA 重新注資日）**排除於** `Volatility`、`Sharpe`、`Sortino`、`Ulcer Index` 與 `Rolling Returns` 分母之外，避免長期 `0.0` 報酬人為拉低波動率並失真 Sharpe；回報物件附註 `active_until: depleted_date`。
  - $\text{TWR}_{\text{total}} = \prod (1 + r_t) - 1$；$\text{CAGR}_{\text{TWR}} = (1 + \text{TWR}_{\text{total}})^{365.25 / \text{calendar\_days}} - 1$。
  - 同步提供 Real TWR / Real CAGR（以實質日報酬序列計算）。
- **Money-Weighted Return (MWR / XIRR)**（衡量投資人實際資金進出下的內部報酬率）：
  - 求解 $\sum_{k} \frac{\text{CF}_k}{(1 + \text{IRR})^{(d_k - d_0)/365.25}} = 0$，其中投入為負、提領與期末淨值為正。使用穩健的 Brent's method (`scipy.optimize.brentq`) 求根，遇多重正負號變換無解或極端情況安全回傳 `null` 與說明。
  - 同時計算 Nominal XIRR 與 Real XIRR（現金流先經 CPI 平減）。
- **風險與下檔指標（基於 TWR 序列，避免 DCA 注入金額掩蓋策略真實回撤）**：
  - Annualized Volatility (`std * sqrt(252)`)
  - Max Drawdown (MDD %)、Peak Date、Trough Date、Recovery Date（或標示 `Unrecovered`）、Max Underwater Duration（交易日與日曆天數）
  - Sharpe Ratio（超額報酬相對於同期間 FRED 3M T-Bill 日均利率，非寫死 `0%`）
  - Sortino Ratio（MAR = 日化 T-Bill 利率或 `0%`）、Calmar Ratio（`CAGR / abs(MDD)`）、Ulcer Index（$\sqrt{\text{mean}(\text{DD}_t^2)}$）
  - Best Calendar Year / Worst Calendar Year、% Positive Months
- **完整審計帳本與互動敘事時間軸（Audit Ledger & Interactive Chart Metadata）**：
  - 紀錄每筆事件：`date`, `event_type` (`INIT` | `DCA` | `WITHDRAWAL` | `DIVIDEND` | `REBALANCE` | `SIGNAL_SWITCH` | `CASH_INTEREST`), `symbol`, `shares_delta`, `price`, `gross_amount`, `tax`, `fee_slippage`, `net_cash_impact`, `notes`。
  - 輸出輕量級 **Run-Length Encoded 生效節點區間** `active_node_intervals`（`{ start_date, end_date, active_node_ids, summary_label }`）與 `chart_event_markers`（`SIGNAL_SWITCH` 與 `DCA_BOOST` 日期事件點），支援前端滑鼠滑過曲線任意日期時零延遲點亮左側 Strategy Tree 生效分支。
  - 提供日淨值時間序列（含名目／實質 NAV、TWR 累積指數、Drawdown、各持倉每日實際權重）及帳本之 **CSV / JSON 匯出**。

#### 2. 多策略與 Benchmark 同場對比
- 一次請求支援 **1–4 組策略** + **1–2 個 Benchmark**（如 `SPY`、`60/40`）。
- **公平對比不變量**：所有同場比較之策略與 Benchmark **強制對齊同一組 `effective_start_date` 與 `effective_end_date`**，並套用**完全相同的外部現金流排程（Initial Capital + DCA + Withdrawal）與成本／稅率設定**，確保比較無偏差。
- **[Agent/Builder Call] Benchmark Preset 規則**：當 Benchmark 指定為內建範本（如 `"Classic 60/40"`）時，該 Benchmark **保留範本自身的目標權重與內部再平衡頻率**（如季度再平衡），僅套用共享的日期區間、外部現金流、預扣稅、摩擦成本與通膨設定，避免主策略的特殊再平衡設定（如 `none` 或 `weekly`）扭曲基準意義。

#### 3. 滾動報酬與歷史股災拆解
- **Rolling Returns**：計算 Rolling `1Y` (252d)、`3Y` (756d)、`5Y` (1260d)、`10Y` (2520d) 年化 TWR 分布（含 `min`, `P10`, `median`, `P90`, `max`, `% positive`, `% beating benchmark`；當回測長度不足某視窗時回傳 `insufficient_history`）。
- **Calendar Return Table**：曆年報酬 × 月份熱力矩陣（Year-by-Month + Annual Total，名目與實質皆可查）。
- **Historical Crisis Breakdown**：內建 4 大歷史危機視窗，自動篩選有重疊之區間，輸出區間報酬、區間 MDD、復原天數與相較 Benchmark 超額報酬：
  - `2000 Dot-Com Crash`: `2000-03-24` ~ `2002-10-09`
  - `2008 Global Financial Crisis`: `2007-10-09` ~ `2009-03-09`
  - `2020 COVID-19 Crash`: `2020-02-19` ~ `2020-03-23`
  - `2022 Inflation & Rate Bear`: `2022-01-03` ~ `2022-10-12`

#### 4. Monte Carlo 模擬與 FIRE 存活率
- **方法論**：對已回測策略產出的**歷史日（或月）TWR 報酬序列**執行 **Circular Block Bootstrap**（預設 `block_size = 21` 交易日 ≈ 1 個月，保留短期波動叢聚與序列相關性；可設 `block_size` 與固定 `random_seed` 確保結果完全可重現）。
  - **[Agent/Builder Call] 跨序列連動抽取**：在同一組 bootstrap 區塊索引上，將 `(strategy_twr, historical_cpi_rate, drawdown_reference_symbol_return)` **同步配對抽取**。如此可完整保留策略報酬、通膨率與外部參考標的（如設定 `Drawdown-Boost DCA` 追蹤 `SPY`）三者間的歷史相關性；若未設定外部參考標的或選擇 `portfolio`，則依模擬組合自身之 TWR 回撤觸發加碼。
- **模擬參數**：`num_simulations`（預設 `1000`，上限 `5000`）、`horizon_years`（`5–40`，預設 `30`）、獨立或繼承之初始資金／DCA／FIRE 提領與通膨設定（模擬層採純資產報酬＋外部現金流向量化推演，計算速度極快）。
- **輸出**：各年度／各月 P10 / P25 / P50 / P75 / P90 淨值扇形曲線（名目與實質）、期末淨值分布直方圖統計、**FIRE Success / Survival Rate**（期末淨值 $> 0$ 佔所有路徑之百分比）、破產時間分布（P10/Median Depletion Year）。

#### 5. 參數敏感度掃描（Parameter Sensitivity Sweep）
- 支援針對策略樹節點（透過節點 `id` 或 JSONPath 指定）或執行設定中的 **1 個或 2 個參數**進行網格掃描，**[Agent/Builder Call]** 支援**數值參數**（如 `SMA window: [50, 100, 150, 200, 250]`）與**離散 Enum 參數**（如 `rebalance_frequency: ["monthly", "quarterly", "annual"]`）。
- **[Agent/Builder Call] 跨格統一對齊**：計算整張網格所有參數組合所需之最大 warmup 天數（例如掃描 `[50..250]` 則取 `250`），強制整張網格對齊**同一組 `effective_start_date` 與 `effective_end_date`**，確保熱力圖每一格比較完全公平，且歷史價格矩陣只需載入與對齊一次。
- **硬性上限**：單次 Sweep 最多 `100` 組參數組合（防止卡死），輸出矩陣化的 `CAGR_TWR`, `Sharpe`, `MDD`, `Calmar`, `XIRR` 供熱力圖檢視過度擬合風險。

---

### 5.5 Data Pipeline & SQLite Schema

#### 資料來源與降級機制
1. **Yahoo Finance (`yfinance`)**：
   - 使用 `yf.Ticker(sym).history(start=..., end=..., auto_adjust=False, actions=True)`。
   - 保留 `Open`, `High`, `Low`, `Close`, `Adj Close`, `Volume`, `Dividends`, `Stock Splits`。
   - *已知限制記錄*：`yfinance` 為非官方端點，偶發限流或歷史配息誤差；架構以 `DataProvider` 抽象隔離，未來可無痛新增 Tiingo / Polygon provider。
2. **FRED Public CSV Endpoints（免 API Key）**：
   - 美國 CPI：`CPIAUCSL`（Monthly, Seasonally Adjusted）。
   - 無風險利率：`DTB3`（Daily 3-Month Treasury Bill Secondary Market Rate）搭配 `TB3MS` 補早年缺值。
   - **Bundled Fallback**：於 repo `data_cache/bundled/` 內附一份預先打包之歷史 CPI 與 3M T-Bill CSV 快照；若首次離線或 FRED 暫時不可達，自動降級使用本機快照並標註資料截止日。
3. **Custom CSV Import**：
   - 使用者可透過 UI/API 上傳自訂 CSV 覆寫或新增標的（強制欄位：`Date`, `Close`；選填：`Open`, `High`, `Low`, `Adj Close`, `Dividends`, `Splits`）。若缺 `Open` 則以 `Close` 補齊；若缺 `Adj Close` 則以 `Close` 與 `Dividends` 自動還原計算總報酬序列。
   - **[Agent/Builder Call] CSV 覆寫保護**：當 `market_cache_meta.source == 'csv'` 時，該標的視為使用者鎖定之自訂資料，**自動更新與一般 `Force Refresh` 不會覆寫**；須透過專用還原端點解除 CSV 鎖定後才恢復自 `yfinance` 抓取。

#### 本機 Parquet 快取策略
- 行情儲存路徑：`data_cache/market/{SYMBOL}.parquet`；總經序列：`data_cache/macro/{SERIES_ID}.parquet`。
- **增量更新與離線重跑**：
  - 查詢 `[req_start, req_end]` 時先檢查本地 Parquet 與 `market_cache_meta`。
  - 若快取已涵蓋請求區間且最後更新在設定的 freshness window（預設 1 個交易日）內，或使用者開啟 **Offline Cache Mode**，完全不發網路請求，直接讀取本機 Parquet。
  - 若僅尾部過期，僅向 `yfinance` 請求增量區間並檢查近期是否有新發生之 `Stock Splits`（若偵測到新拆股，自動觸發該標的完整重抓以確保 split-adjusted 歷史一致）。
  - 提供手動 `Force Refresh` 按鈕／端點重新整理指定標的。

#### SQLite Schema (`data_cache/backtester.db`)
```sql
CREATE TABLE strategies (
    id TEXT PRIMARY KEY,           -- UUID
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    is_preset INTEGER DEFAULT 0,   -- 1 = built-in preset
    tree_json TEXT NOT NULL,       -- Strategy Tree AST JSON
    default_config_json TEXT NOT NULL, -- BacktestConfig JSON (cashflow/tax/rebalance/friction)
    tags_json TEXT DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE comparison_sets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    strategy_ids_json TEXT NOT NULL,   -- Ordered list of 1..4 strategy IDs
    benchmarks_json TEXT NOT NULL,     -- List of 0..2 benchmark tickers/presets
    shared_config_json TEXT NOT NULL,  -- Unified date range, cashflow, tax, friction
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE backtest_runs (
    id TEXT PRIMARY KEY,
    run_type TEXT NOT NULL,        -- 'single' | 'comparison' | 'monte_carlo' | 'sweep'
    strategy_id TEXT,              -- Nullable if comparison or ad-hoc
    title TEXT NOT NULL,
    request_json TEXT NOT NULL,    -- Exact frozen input payload (AST + config) for reproducibility
    summary_json TEXT NOT NULL,    -- Core metrics & alignment_notice
    result_blob_path TEXT,         -- Optional compressed JSON/Parquet path in data_cache/runs/ for large time series & ledger
    created_at TEXT NOT NULL
);

CREATE TABLE market_cache_meta (
    symbol TEXT PRIMARY KEY,
    source TEXT NOT NULL,          -- 'yfinance' | 'fred' | 'csv'
    first_date TEXT NOT NULL,
    last_date TEXT NOT NULL,
    row_count INTEGER NOT NULL,
    last_fetched_at TEXT NOT NULL
);
```
*設計說明*：將體積較大的日線淨值序列與數千行帳本（`result_blob_path`）存為 `data_cache/runs/{run_id}.json.gz` 或 Parquet，避免 SQLite 膨脹，同時保有完整快照列表與秒開歷史回測紀錄之能力。

---

### 5.6 API Surface Overview (FastAPI `/api/v1`)
- `GET /health` — 服務狀態與離線／連線能力檢查。
- **Data**：
  - `GET /data/tickers/{symbol}/meta` — 檢查標的快取與可用起訖日。
  - `POST /data/refresh` — 手動更新指定標的或總經序列（跳過 `source='csv'` 之鎖定標的）。
  - `POST /data/import-csv` — 上傳自訂標的 CSV。
  - `DELETE /data/tickers/{symbol}/csv` — 解除自訂 CSV 鎖定並還原回 `yfinance` 資料源。
- **Strategies & Comparison Sets**：
  - `GET /strategies` / `POST /strategies` / `PUT /strategies/{id}` / `DELETE /strategies/{id}`
  - `GET /strategies/presets` — 取得 6 套內建範本。
  - `POST /strategies/validate` — 驗證 Strategy Tree AST、自動補齊節點 `id`、回傳展開所需標的與最大 warmup 天數。
  - `GET /comparison-sets` / `POST /comparison-sets` / `PUT /comparison-sets/{id}` / `DELETE /comparison-sets/{id}` — 管理多策略比較組合。
- **Backtest & Analysis**：
  - `POST /backtest/run` — 執行單一或多策略＋Benchmark 對比回測（可傳入 `comparison_set_id` 或 inline `{ strategies, benchmarks, shared_config }`，及 `save_snapshot: bool`）。
  - `POST /backtest/monte-carlo` — 執行 Block Bootstrap Monte Carlo 模擬。
  - `POST /backtest/sweep` — 執行 1D/2D 參數敏感度掃描。
  - `GET /runs` / `GET /runs/{id}` / `DELETE /runs/{id}` — 讀取或刪除歷史快照。
  - `GET /runs/{id}/export?format=csv|json` — 下載完整交易與股息帳本。

---

### 5.7 Builder-Owned Decisions
- **授權實作工程師自行決定（Builder-Owned）**：
  - Python 專案套件結構與 `pyproject.toml` 詳細相依版本（如 `fastapi`, `uvicorn`, `pandas`, `numpy`, `scipy`, `yfinance`, `pyarrow`, `pydantic`, `pytest`）。
  - Pydantic model 類別命名、內部 FastAPI error envelope 格式與 HTTP status code 細節。
  - Parquet compression 參數與 `.json.gz` run blob 編碼格式。

---

### 5.8 UI/UX Design System（已核准定案 — Craft Fintech Luxury）
- **介面語言**：English UI。
- **雙主題系統（預設啟動：Light，右上角一鍵切換 Dark）**：
  - **Light Theme（預設 — Concept A: Editorial Paper & Ink Elevated）**：
    - `--bg-ground`: `#F7F5F0`（Archival warm paper 搭配極細微紙紋噪點底紋），`--bg-surface`: `#EFECE4`（Secondary pane），`--border-hairline`: `#D6D1C4`（1px 結構／反光細線）。
    - `--text-primary`: `#181816`，`--text-muted`: `#64615A`。
    - `--color-accent`（Primary CTA 與 Nominal 主曲線）: `#155E3D`（Heritage forest green，`--on-accent: #FFFFFF`）。
    - `--color-real-curve`: `#3F3F3A`，`--color-benchmark`: `#78716C`（虛線），`--color-drawdown`: `#9B2226`（Oxblood red），`--color-marker`: `#B45309`（Warm brass 事件菱形）。
  - **Dark Theme（Concept B: Obsidian Carbon Precision Elevated）**：
    - `--bg-ground`: `#0B0D10`（Matte carbon 搭配細微碳黑噪點底紋＋頂緣極克制暖黃銅／翡翠環境微光），`--bg-surface`: `#111419`（Elevated slate pane），`--border-hairline`: `#222730`。
    - `--text-primary`: `#F0EFEA`，`--text-muted`: `#8B93A1`。
    - `--color-accent`（Primary CTA 與啟用指示點）: `#D98A16`（Signal brass，`--on-accent: #0B0D10`）。
    - `--color-strategy-curve`: `#2DD4A0`（Institutional emerald），`--color-real-curve`: `#94A3B8`，`--color-benchmark`: `#60A5FA`（Steel blue），`--color-drawdown`: `#E05252`。
- **材質層次與 Anti-Slop 紀律**：
  - 90–95% 中性底色＋1px 細線分隔開放式網格；**頂部導覽列與浮動十字準線 Tooltip 採毛玻璃材質（`backdrop-filter: blur(10px)`）與極輕環境層次**，其餘主面板維持開放排版、**禁止箱中箱多層嵌套圓角卡片、禁止紫色／薰衣草色、禁止浮誇漸層按鈕與廉價霓虹光暈**。
  - 銳利金融圓角 `2px–4px`（`--radius-sm: 2px`, `--radius-md: 4px`）。
  - 所有圖示統一使用 SVG（`lucide-react`），**禁止使用 emoji 作為圖示**；一般文字對比度 $\ge 4.5:1$（WCAG AA）。
- **流暢微動效（`framer-motion`，精品金融科技級 200–350ms Spring）**：
  - 全站尊重 `prefers-reduced-motion`；KPI 帶支援 **滾動數字計數器** 與 **微型走勢 Sparkline**（Stress Test 頁面之 `FIRE Survival` 附圓環進度條）。
  - 頂部導覽分頁採彈性滑動底線（`layoutId`）、Strategy Tree 節點展開／收合與拖拉重排平滑過渡、主曲線具流暢繪製進場動畫。
- **字體系統（Typography）**：
  - 策略標題與分析標題：`Newsreader`（Editorial serif）。
  - 介面控制與標籤：`IBM Plex Sans`。
  - 數據指標、Ticker、百分比與條件數值：`JetBrains Mono` 搭配 `font-variant-numeric: tabular-nums`。
- **資訊架構與「活」圖表互動敘事**：
  - **頂部 52px 毛玻璃細線導覽列**：Brand wordmark（`FOLIO // BACKTESTER`）、4 個文字分頁（`Workbench` | `Compare` | `Stress Test` | `Library & Data`）、策略快速切換選單、日期區間選擇器、Light/Dark 切換鍵、單一實心主鍵 `Run Backtest`。
  - **全寬 1px 細線分隔 KPI 帶**：`TWR CAGR`、`XIRR`、`Max Drawdown`、`Sharpe`、`Real Ending Value` / `FIRE Survival`（含 Sparkline）。
  - **`Workbench` 32% / 68% 垂直細線分割工作區**：
    - **左欄（32%）**：**跨面板連動之階層縮排邏輯樹編輯器（Living Strategy Tree Editor）**，支援點擊內嵌編輯、新增／包裹／刪除、**同層節點拖拉重排**、即時內聯驗證與 `Visual | JSON` 切換；**滑鼠停留在右側曲線任一日期時，左側即時點亮當下生效分支（亮色左光條＋`ACTIVE ON YYYY-MM-DD` 徽章）並淡化非生效分支**。下方為緊湊細線參數設定列。
    - **右欄（68%）**：分頁分析畫布（`Equity & Drawdown` | `Rolling & Crises` | `Allocation` | `Ledger`）。主曲線疊加 **半透明股災陰影標註帶（`2008 GFC` / `2020 COVID` / `2022 Bear`，點擊可縮放檢視）**、**黃銅菱形事件點（`SIGNAL_SWITCH` / `DCA_BOOST`）**、**滑鼠拖選任意區間即時顯示浮動 `Selected Range: +X.X% CAGR` 標籤**，並與下方 `Underwater Drawdown` 共享毛玻璃十字準線連動。
  - **底部狀態列**：顯示 `Local Cache · Offline Ready` 與對齊後實際日期區間提示（`alignment_notice`）。
- **統一圖表引擎（Apache ECharts + `echarts-gl`）**：
  - 涵蓋 30 年日線連動縮放曲線、Allocation 堆疊面積圖、Rolling CAGR 分布圖、Calendar 年月報酬熱力矩陣、**Monte Carlo 漸層光譜 P10–P90 扇形帶**，以及 **Parameter Sensitivity Sweep 支援 `2D Heatmap | 3D Surface`（`echarts-gl` 互動 3D 地形曲面與高地最佳點浮動標註）切換**。

---

## 6. Verification Strategy（實作階段之必過檢查）

所有財務數學不變量皆須於純 Python `tests/` 中以確定性合成資料（Synthetic Price Series）與 `pytest` 驗證，不依賴外部網路：
1. **Buy-and-Hold Parity Test**：0% 預扣稅、0 手續費／滑價、`same_close` 免費 DRIP 之單一標的回測，期末淨值與理論 `Adj Close` 總報酬誤差 $< 0.01\%$。
2. **Dividend Withholding & Cash Pool Test**：驗證 `0% / 15% / 30%` 預扣稅精確扣減配息，且 `cash_pool` 模式配息在下次再平衡前維持現金並受 `tbill` 生息影響。
3. **Anti-Lookahead Mutation Test**：固定 `start..T` 資料不變，僅竄改 `T+1` 日之股價（不改 `T+1` open 若在測試區間），確認 `next_open` 模式下截至 `T` 日之所有訊號決策與 `T+1` 開盤應執行股數完全不變。
4. **TWR vs XIRR Separation Test**：在固定 +10%/yr 合成價格序列上執行不規則大額 DCA 與提領，驗證 TWR 恆為 +10%/yr 而 XIRR 準確反應加碼在低點／高點的真實資金加權報酬。
5. **Step-up & Drawdown-Boost DCA Test**：驗證年度 +5% 遞增與多層回撤門檻（`-10% -> +25%`、`-20% -> +50%`）在合成下跌序列上的每一期投入金額精確相符。
6. **FIRE Depletion & Inflation Test**：驗證通膨調整提領在熊市下正確觸發 `depleted_date` 且資產不為負，且固定通膨率下 Real CAGR 精確符合 Fisher equation $(1 + r_{\text{nom}}) / (1 + i) - 1$。
7. **Monte Carlo Reproducibility Test**：相同 `random_seed` 連續執行兩次輸出完全一致的百分位數與 FIRE 存活率。
8. **Frontend Build Check**：`tsc --noEmit` 與 `vite build` 零錯誤通過。
