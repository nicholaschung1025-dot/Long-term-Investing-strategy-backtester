export const MAX_BACKTEST_STRATEGIES = 4;
export const MAX_BACKTEST_BENCHMARKS = 2;

export function toggleLimited<T>(
  items: T[],
  item: T,
  limit: number,
  keyOf: (item: T) => string,
): T[] {
  const key = keyOf(item);
  if (items.some((existing) => keyOf(existing) === key)) {
    return items.filter((existing) => keyOf(existing) !== key);
  }
  if (items.length >= limit) return items;
  return [...items, item];
}
