import React from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  Activity,
  Database,
  GitCompareArrows,
  Layers,
  Moon,
  Play,
  SlidersHorizontal,
  Sun,
  WifiOff,
} from "lucide-react";
import type { AlignmentNotice, MainTab, StrategyPreset, ThemeMode } from "../api/types";
import { AmbientBackdrop } from "./AmbientBackdrop";
import { StatefulButton } from "./StatefulButton";

interface AppShellProps {
  activeTab: MainTab;
  onTabChange: (tab: MainTab) => void;
  theme: ThemeMode;
  onToggleTheme: () => void;
  presets: StrategyPreset[];
  selectedPresetId: string;
  onSelectPreset: (id: string) => void;
  startDate: string;
  endDate: string;
  onStartDateChange: (val: string) => void;
  onEndDateChange: (val: string) => void;
  offlineOnly: boolean;
  onToggleOffline: () => void;
  isRunning: boolean;
  onRunBacktest: () => void;
  alignmentNotice: AlignmentNotice | null;
  statusError: string | null;
  baseCurrency?: string;
  children: React.ReactNode;
}

const TABS: { id: MainTab; label: string; icon: React.ComponentType<{ size?: number }> }[] = [
  { id: "workbench", label: "Workbench", icon: Layers },
  { id: "compare", label: "Compare", icon: GitCompareArrows },
  { id: "stress", label: "Stress Test", icon: Activity },
  { id: "library", label: "Library & Data", icon: Database },
];

export const AppShell: React.FC<AppShellProps> = ({
  activeTab,
  onTabChange,
  theme,
  onToggleTheme,
  presets,
  selectedPresetId,
  onSelectPreset,
  startDate,
  endDate,
  onStartDateChange,
  onEndDateChange,
  offlineOnly,
  onToggleOffline,
  isRunning,
  onRunBacktest,
  alignmentNotice,
  statusError,
  baseCurrency = "USD",
  children,
}) => {
  return (
    <div style={{ display: "flex", flexDirection: "column", minHeight: "100vh", position: "relative", zIndex: 1 }}>
      <AmbientBackdrop />
      <header
        className="frosted no-print"
        style={{
          position: "sticky",
          top: 0,
          zIndex: 40,
          height: 52,
          borderBottom: "1px solid var(--hairline)",
          padding: "0 16px",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 12,
        }}
      >
        {/* Left: Brand & Nav Tabs */}
        <div style={{ display: "flex", alignItems: "center", gap: 14, minWidth: 0 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
            <SlidersHorizontal size={16} color="var(--accent)" />
            <span className="serif-title shiny-text" style={{ fontSize: 18, fontWeight: 600 }}>
              FOLIO
            </span>
            <span
              className="mono-num brand-subbadge"
              style={{
                fontSize: 10,
                letterSpacing: "0.08em",
                color: "var(--text-muted)",
                borderLeft: "1px solid var(--hairline)",
                paddingLeft: 8,
                whiteSpace: "nowrap",
              }}
            >
              US EQUITIES · USD
            </span>
          </div>

          <nav style={{ display: "flex", alignItems: "center", height: 52, gap: 2, flexShrink: 0 }}>
            {TABS.map((tab) => {
              const Icon = tab.icon;
              const active = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => onTabChange(tab.id)}
                  style={{
                    position: "relative",
                    height: "100%",
                    border: "none",
                    background: "transparent",
                    padding: "0 9px",
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 5,
                    fontSize: 12.5,
                    fontWeight: active ? 600 : 500,
                    color: active ? "var(--text-primary)" : "var(--text-muted)",
                    cursor: "pointer",
                    whiteSpace: "nowrap",
                    flexShrink: 0,
                  }}
                >
                  <Icon size={13} />
                  <span>{tab.label}</span>
                  {active && (
                    <motion.div
                      layoutId="nav-underline"
                      transition={{ type: "spring", stiffness: 380, damping: 32 }}
                      style={{
                        position: "absolute",
                        left: 6,
                        right: 6,
                        bottom: 0,
                        height: 2,
                        background: "var(--accent)",
                      }}
                    />
                  )}
                </button>
              );
            })}
          </nav>
        </div>

        {/* Right: Preset Selector, Dates, Theme, Run CTA */}
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
          <select
            aria-label="Strategy Preset"
            className="select"
            value={selectedPresetId}
            onChange={(e) => onSelectPreset(e.target.value)}
            style={{ maxWidth: 168 }}
          >
            <option value="">Custom Strategy</option>
            {presets.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>

          <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
            <input
              aria-label="Start Date"
              type="date"
              className="input mono-num"
              value={startDate}
              onChange={(e) => onStartDateChange(e.target.value)}
              style={{ width: 112 }}
            />
            <span style={{ color: "var(--text-muted)", fontSize: 11.5 }}>to</span>
            <input
              aria-label="End Date"
              type="date"
              className="input mono-num"
              value={endDate}
              onChange={(e) => onEndDateChange(e.target.value)}
              style={{ width: 112 }}
            />
          </div>

          <button
            type="button"
            className="btn btn-sm"
            onClick={onToggleOffline}
            title={offlineOnly ? "Offline Cache Only" : "Allow Auto Fetch on Run"}
            style={{
              borderColor: offlineOnly ? "var(--accent)" : "var(--hairline)",
              color: offlineOnly ? "var(--accent)" : "var(--text-muted)",
            }}
          >
            <WifiOff size={13} />
            <span>{offlineOnly ? "Offline" : "Live"}</span>
          </button>

          <button
            type="button"
            className="btn btn-sm"
            onClick={onToggleTheme}
            title={`Switch to ${theme === "light" ? "Obsidian Dark" : "Editorial Light"}`}
            aria-label="Toggle theme"
          >
            {theme === "light" ? <Moon size={14} /> : <Sun size={14} />}
          </button>

          <StatefulButton
            className="btn btn-primary"
            onClick={onRunBacktest}
            disabled={isRunning}
            style={{ minWidth: 112 }}
            isLoading={isRunning}
            hasError={Boolean(statusError)}
            doneLabel="Done"
            loadingLabel="Running"
            icon={<Play size={13} />}
          >
            Run
          </StatefulButton>
        </div>

        <AnimatePresence>
          {isRunning && (
            <motion.div
              key="run-progress"
              className="run-progress-track"
              role="progressbar"
              aria-label="Running backtest"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0, transition: { duration: 0.15 } }}
            >
              <div className="run-progress-bar" />
            </motion.div>
          )}
        </AnimatePresence>
      </header>

      <main style={{ flex: 1, minHeight: 0 }}>{children}</main>

      <footer
        className="frosted no-print"
        style={{
          height: 36,
          borderTop: "1px solid var(--hairline)",
          padding: "0 16px",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          fontSize: 12,
          color: "var(--text-muted)",
          gap: 12,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 10, minWidth: 0 }}>
          <span
            className="mono-num"
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
              color: "var(--text-primary)",
              fontWeight: 500,
              flexShrink: 0,
            }}
          >
            <span
              style={{
                width: 7,
                height: 7,
                borderRadius: "50%",
                background: statusError ? "var(--negative)" : "var(--positive)",
              }}
            />
            {offlineOnly ? "Local Cache · Offline Ready" : "Local Cache · Live Fetch Enabled"}
          </span>
          {statusError ? (
            <span style={{ color: "var(--negative)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {statusError}
            </span>
          ) : alignmentNotice ? (
            <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {alignmentNotice.message} ({alignmentNotice.effective_start_date} to {alignmentNotice.effective_end_date})
            </span>
          ) : (
            <span>Ready to simulate 10–30+ year horizons</span>
          )}
        </div>
        <div className="mono-num" style={{ flexShrink: 0, fontSize: 11 }}>
          Long-Only · Dual-Ledger Exact · {baseCurrency}
        </div>
      </footer>
    </div>
  );
};
