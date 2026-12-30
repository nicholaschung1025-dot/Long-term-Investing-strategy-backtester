import React, { Suspense, lazy, useCallback, useEffect, useState } from "react";
import { api, createDefaultConfig } from "./api/client";
import type {
  BacktestConfig,
  BacktestRunResponse,
  BenchmarkSpec,
  CacheMeta,
  ComparisonSetRecord,
  MainTab,
  RunSummaryRecord,
  StrategyNode,
  StrategyPreset,
  StrategyRecord,
  ThemeMode,
} from "./api/types";
import { AppShell } from "./components/AppShell";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { ensureNodeIds } from "./components/StrategyTreeEditor";
import { WorkbenchPage } from "./pages/WorkbenchPage";

const ComparePage = lazy(() =>
  import("./pages/ComparePage").then((m) => ({ default: m.ComparePage })),
);
const LibraryDataPage = lazy(() =>
  import("./pages/LibraryDataPage").then((m) => ({ default: m.LibraryDataPage })),
);
const StressTestPage = lazy(() =>
  import("./pages/StressTestPage").then((m) => ({ default: m.StressTestPage })),
);
import { unwrapRunDetail } from "./utils/runs";
import { loadWorkspaceState, mergeConfigDefaults, saveWorkspaceState } from "./utils/workspace";

const INITIAL_TREE: StrategyNode = ensureNodeIds({
  type: "weight",
  method: "specified",
  weights: [0.6, 0.4],
  children: [
    { type: "asset", symbol: "SPY" },
    { type: "asset", symbol: "AGG" },
  ],
});

// Captured once at module load so loadWorkspaceState() is not re-parsed per state initializer.
const restoredWorkspace = loadWorkspaceState();

export const App: React.FC = () => {
  const [theme, setTheme] = useState<ThemeMode>(() => {
    const saved = localStorage.getItem("folio-theme");
    return saved === "dark" ? "dark" : "light";
  });
  const [activeTab, setActiveTab] = useState<MainTab>("workbench");
  const [presets, setPresets] = useState<StrategyPreset[]>([]);
  const [selectedPresetId, setSelectedPresetId] = useState<string>(restoredWorkspace?.selectedPresetId ?? "");
  const [savedStrategies, setSavedStrategies] = useState<StrategyRecord[]>([]);
  const [comparisonSets, setComparisonSets] = useState<ComparisonSetRecord[]>([]);
  const [tickers, setTickers] = useState<CacheMeta[]>([]);
  const [runs, setRuns] = useState<RunSummaryRecord[]>([]);

  const [strategyName, setStrategyName] = useState(restoredWorkspace?.strategyName ?? "60/40 Classic");
  const [tree, setTree] = useState<StrategyNode>(() =>
    restoredWorkspace ? ensureNodeIds(restoredWorkspace.tree) : INITIAL_TREE,
  );
  const [config, setConfig] = useState<BacktestConfig>(() => restoredWorkspace?.config ?? createDefaultConfig());
  const [benchmarks, setBenchmarks] = useState<BenchmarkSpec[]>(
    restoredWorkspace?.benchmarks ?? [{ kind: "ticker", value: "SPY", label: "SPY" }],
  );

  const [offlineOnly, setOfflineOnly] = useState(restoredWorkspace?.offlineOnly ?? false);
  const [isRunning, setIsRunning] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [runResult, setRunResult] = useState<BacktestRunResponse | null>(null);
  const [provenanceDrift, setProvenanceDrift] = useState<string[]>([]);
  const [snapshotFingerprint, setSnapshotFingerprint] = useState<string | null>(null);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("folio-theme", theme);
  }, [theme]);

  const refreshMetadata = useCallback(async () => {
    const [p, s, cs, t, r] = await Promise.all([
      api.listPresets(),
      api.listStrategies(),
      api.listComparisonSets(),
      api.listTickers(),
      api.listRuns(),
    ]);
    setPresets(p);
    setSavedStrategies(s);
    setComparisonSets(cs);
    setTickers(t);
    setRuns(r);
    return { presets: p, tickers: t };
  }, []);

  const executeBacktest = useCallback(
    async (override?: { name?: string; tree?: StrategyNode; config?: BacktestConfig }) => {
      setIsRunning(true);
      setStatusError(null);
      // Fresh run: any previous snapshot provenance drift no longer applies.
      setProvenanceDrift([]);
      setSnapshotFingerprint(null);
      try {
        const activeName = override?.name ?? strategyName;
        const activeTree = override?.tree ?? tree;
        const activeCfg = override?.config ?? config;
        const res = await api.runBacktest({
          strategies: [{ name: activeName, tree: activeTree }],
          benchmarks,
          config: activeCfg,
          offline_only: offlineOnly,
          save_snapshot: true,
          title: activeName,
        });
        setRunResult(res);
        const r = await api.listRuns();
        setRuns(r);
      } catch (e) {
        setStatusError(e instanceof Error ? e.message : "Backtest failed");
      } finally {
        setIsRunning(false);
      }
    },
    [strategyName, tree, config, benchmarks, offlineOnly],
  );

  useEffect(() => {
    let mounted = true;
    (async () => {
      try {
        const { presets: loadedPresets } = await refreshMetadata();
        if (!mounted || restoredWorkspace || !loadedPresets.length) return;
        const first = loadedPresets[0];
        const hydrated = ensureNodeIds(first.tree);
        setSelectedPresetId(first.id);
        setStrategyName(first.name);
        setTree(hydrated);
        setConfig(first.default_config);
      } catch (e) {
        if (mounted) setStatusError(e instanceof Error ? e.message : "Backend unreachable");
      }
    })();
    return () => {
      mounted = false;
    };
  }, [refreshMetadata]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      saveWorkspaceState({
        version: 1,
        strategyName,
        selectedPresetId,
        tree,
        config,
        benchmarks,
        offlineOnly,
      });
    }, 350);
    return () => window.clearTimeout(timer);
  }, [strategyName, selectedPresetId, tree, config, benchmarks, offlineOnly]);

  const handleSelectPreset = (id: string) => {
    setSelectedPresetId(id);
    if (!id) return;
    const preset = presets.find((p) => p.id === id);
    if (!preset) return;
    const hydrated = ensureNodeIds(preset.tree);
    setStrategyName(preset.name);
    setTree(hydrated);
    setConfig(preset.default_config);
  };

  const handleToggleTheme = () => {
    const next: ThemeMode = theme === "light" ? "dark" : "light";
    // Update CSS tokens before render so chart useMemo recomputes with new colors.
    document.documentElement.setAttribute("data-theme", next);
    setTheme(next);
  };

  const handleSaveStrategy = async () => {
    setIsSaving(true);
    setStatusError(null);
    try {
      await api.createStrategy({
        name: strategyName.trim() || "Custom Strategy",
        description: "Saved from FOLIO Workbench",
        tree,
        default_config: config,
        tags: ["custom"],
      });
      await refreshMetadata();
    } catch (e) {
      setStatusError(e instanceof Error ? e.message : "Save failed");
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <AppShell
      activeTab={activeTab}
      onTabChange={setActiveTab}
      theme={theme}
      onToggleTheme={handleToggleTheme}
      presets={presets}
      selectedPresetId={selectedPresetId}
      onSelectPreset={handleSelectPreset}
      startDate={config.start_date ?? ""}
      endDate={config.end_date ?? ""}
      onStartDateChange={(val) => setConfig((c) => ({ ...c, start_date: val || null }))}
      onEndDateChange={(val) => setConfig((c) => ({ ...c, end_date: val || null }))}
      offlineOnly={offlineOnly}
      onToggleOffline={() => setOfflineOnly((o) => !o)}
      isRunning={isRunning}
      onRunBacktest={() => void executeBacktest()}
      alignmentNotice={runResult?.alignment_notice ?? null}
      statusError={statusError}
      baseCurrency={
        runResult?.strategies?.[0]?.fx_exposure?.base_currency ??
        (config.fx_enabled ? (config.base_currency ?? "USD") : "USD")
      }
    >
      <ErrorBoundary resetKey={activeTab}>
        {activeTab === "workbench" && (
          <WorkbenchPage
            strategyName={strategyName}
            onStrategyNameChange={(n) => {
              setStrategyName(n);
              setSelectedPresetId("");
            }}
            tree={tree}
            onTreeChange={(next) => {
              setTree(next);
              setSelectedPresetId("");
            }}
            config={config}
            onConfigChange={setConfig}
            benchmarks={benchmarks}
            onBenchmarksChange={setBenchmarks}
            runResult={runResult}
            theme={theme}
            onSaveStrategy={() => void handleSaveStrategy()}
            isSaving={isSaving}
            availableSymbols={tickers
              .filter((t) => t.source === "yfinance" || t.source === "csv")
              .map((t) => t.symbol)}
            provenanceDrift={provenanceDrift}
            snapshotFingerprint={snapshotFingerprint}
          />
        )}

        {activeTab === "compare" && (
          <Suspense fallback={<div className="panel" style={{ padding: 24, fontSize: 13, color: "var(--text-muted)" }}>Loading Compare view…</div>}>
            <ComparePage
              presets={presets}
              savedStrategies={savedStrategies}
              comparisonSets={comparisonSets}
              currentName={strategyName}
              currentTree={tree}
              sharedConfig={config}
              offlineOnly={offlineOnly}
              theme={theme}
              onRefreshSets={() => void refreshMetadata()}
              onConfigChange={setConfig}
            />
          </Suspense>
        )}

        {activeTab === "stress" && (
          <Suspense fallback={<div className="panel" style={{ padding: 24, fontSize: 13, color: "var(--text-muted)" }}>Loading Stress Test view…</div>}>
            <StressTestPage
              strategyName={strategyName}
              tree={tree}
              config={config}
              offlineOnly={offlineOnly}
              theme={theme}
            />
          </Suspense>
        )}

        {activeTab === "library" && (
          <Suspense fallback={<div className="panel" style={{ padding: 24, fontSize: 13, color: "var(--text-muted)" }}>Loading Library & Data view…</div>}>
            <LibraryDataPage
              tickers={tickers}
              presets={presets}
              savedStrategies={savedStrategies}
              runs={runs}
              onRefreshAll={async () => {
                await refreshMetadata();
              }}
              onLoadStrategy={(name, item) => {
                setStrategyName(name);
                setTree(ensureNodeIds(item.tree));
                setConfig(item.default_config);
                setSelectedPresetId("is_preset" in item && !item.is_preset ? "" : item.id);
                setActiveTab("workbench");
              }}
              onLoadRun={async (runId) => {
                try {
                  const loaded = await api.getRun(runId);
                  const unwrapped = unwrapRunDetail(loaded);
                  if (!unwrapped) {
                    setStatusError("Snapshot result payload is missing or empty.");
                    return;
                  }
                  setStatusError(null);
                  setRunResult(unwrapped);
                  const request = loaded.request as {
                    config?: unknown;
                    benchmarks?: BenchmarkSpec[];
                    strategies?: { tree?: StrategyNode; strategy_id?: string | null }[];
                  };
                  if (request.config) {
                    setConfig(mergeConfigDefaults(request.config));
                  }
                  if (Array.isArray(request.strategies) && request.strategies[0]?.tree) {
                    setTree(ensureNodeIds(request.strategies[0].tree));
                  }
                  if (Array.isArray(request.benchmarks)) {
                    setBenchmarks(request.benchmarks);
                  }
                  const matchedStrategyId = loaded.strategy_id ?? request.strategies?.[0]?.strategy_id ?? "";
                  const matchedPreset = matchedStrategyId
                    ? presets.find((p) => p.id === matchedStrategyId)
                    : undefined;
                  setSelectedPresetId(matchedPreset ? matchedPreset.id : "");
                  // Compare snapshot data provenance against the current cache.
                  const notice = unwrapped.alignment_notice;
                  setSnapshotFingerprint(notice.data_fingerprint ?? null);
                  const drift: string[] = [];
                  if (notice.symbol_provenance) {
                    const snapTime = Date.parse(loaded.created_at);
                    for (const [sym, prov] of Object.entries(notice.symbol_provenance)) {
                      const meta = tickers.find((t) => t.symbol === sym);
                      if (!meta) continue;
                      const m = prov.match(/(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})/);
                      const spanOutOfBounds = Boolean(m && (m[1] < meta.first_date || m[2] > meta.last_date));
                      const cacheUpdatedAfter =
                        Number.isFinite(snapTime) &&
                        Date.parse(meta.last_fetched_at) > snapTime;
                      if (spanOutOfBounds || cacheUpdatedAfter) {
                        drift.push(
                          `${sym}: snapshot ${m ? `${m[1]}..${m[2]}` : "saved"}, cache ${meta.first_date}..${meta.last_date} (updated ${meta.last_fetched_at.slice(0, 10)})`,
                        );
                      }
                    }
                  }
                  setProvenanceDrift(drift);
                  setStrategyName(loaded.title || unwrapped.strategies[0].name);
                  setActiveTab("workbench");
                  window.scrollTo(0, 0);
                } catch (e) {
                  setStatusError(e instanceof Error ? e.message : "Failed to load run snapshot");
                }
              }}
            />
          </Suspense>
        )}
      </ErrorBoundary>
    </AppShell>
  );
};
