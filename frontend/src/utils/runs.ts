import type { BacktestRunResponse, RunDetailRecord, RunSummaryRecord } from "../api/types";

export function formatRunWindow(run: RunSummaryRecord): string {
  const notice = run.summary?.alignment_notice;
  if (notice?.effective_start_date && notice?.effective_end_date) {
    return `${notice.effective_start_date} → ${notice.effective_end_date}`;
  }
  return run.created_at ? run.created_at.slice(0, 10) : "—";
}

export function formatRunStrategies(run: RunSummaryRecord): string {
  const names = run.summary?.strategy_names;
  if (Array.isArray(names) && names.length > 0) {
    return names.join(", ");
  }
  return run.run_type || "single";
}

export function unwrapRunDetail(detail: RunDetailRecord): BacktestRunResponse | null {
  const res = detail?.result;
  if (!res || !Array.isArray(res.strategies) || res.strategies.length === 0) {
    return null;
  }
  return {
    ...res,
    run_id: res.run_id ?? detail.id,
  };
}
