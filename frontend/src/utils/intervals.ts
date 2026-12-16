import type { ActiveNodeInterval } from "../api/types";

export function findActiveInterval(
  intervals: ActiveNodeInterval[],
  date: string | null,
): ActiveNodeInterval | null {
  if (!date || intervals.length === 0) return null;
  let lo = 0;
  let hi = intervals.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const iv = intervals[mid];
    if (date < iv.start_date) {
      hi = mid - 1;
    } else if (date > iv.end_date) {
      lo = mid + 1;
    } else {
      return iv;
    }
  }
  return null;
}
