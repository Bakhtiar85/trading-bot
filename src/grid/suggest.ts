/**
 * Range suggestion: arithmetic only, no AI. The result is only ever a SUGGESTION, shown in emails
 * and on the status page; it takes effect only if you copy it into your control sheet.
 *
 * Why a fixed +-8% around the current price: backtested on rolling 60-day windows over a year of
 * PAXG and BTC (grid-exit, 2 confirmations, 10% stop), +-8% was the most consistent choice across
 * both. Sizing the range by volatility (ATR) helped on one asset and hurt on the other, and wider
 * ranges were worse on both (the sell-below-range exit triggers later). The differences were small:
 * the market's direction matters far more than the range formula. The typical daily move (ATR) is
 * still reported, for your own judgement.
 */
import type { GridConfig, SymbolFilters } from '../types';
import { computeGridPlan, gridSpacingPercent, roundToStep } from './index';

export interface DailyCandle {
  high: number;
  low: number;
  close: number;
}

/** Average true range over the last `period` candles, as a fraction of the last close (0.02 = 2%). */
export function atrFraction(candles: DailyCandle[], period = 14): number | null {
  if (candles.length < period + 1) return null;
  const recent = candles.slice(-(period + 1));
  let sum = 0;
  for (let i = 1; i < recent.length; i++) {
    const c = recent[i] as DailyCandle;
    const prevClose = (recent[i - 1] as DailyCandle).close;
    sum += Math.max(c.high - c.low, Math.abs(c.high - prevClose), Math.abs(c.low - prevClose));
  }
  const last = recent.at(-1) as DailyCandle;
  return sum / period / last.close;
}

export interface SuggestOptions {
  /** Range half-width as a fraction of the price (0.08 = +-8%). */
  halfWidth: number;
  /** Most grid levels to suggest, and the smallest spacing between them (fraction, after rounding). */
  maxLevels: number;
  minSpacing: number;
}

export const DEFAULT_SUGGEST: SuggestOptions = { halfWidth: 0.08, maxLevels: 10, minSpacing: 0.015 };

export interface RangeSuggestion {
  lowerBound: number;
  upperBound: number;
  /** null when no level count fits the capital and the exchange minimums. */
  levels: number | null;
  spacingPercent: number | null;
}

/** Round a price to a "nice" value for typing into a sheet: about 3 significant figures. */
function nice(price: number, tickSize: number, mode: 'down' | 'up'): number {
  const magnitude = 10 ** Math.max(0, Math.floor(Math.log10(price)) - 2);
  return roundToStep(price, Math.max(magnitude, tickSize), mode);
}

/** The most levels (<= maxLevels) whose orders all pass the minimums and whose spacing clears fees comfortably. */
export function bestLevels(
  grid: Pick<GridConfig, 'symbol' | 'capitalUsdt' | 'lowerBound' | 'upperBound'>,
  filters: SymbolFilters,
  opts: Pick<SuggestOptions, 'maxLevels' | 'minSpacing'> = DEFAULT_SUGGEST,
): { levels: number; spacingPercent: number } | null {
  for (let levels = opts.maxLevels; levels >= 2; levels--) {
    try {
      const spacing = gridSpacingPercent(computeGridPlan({ ...grid, levels }, filters));
      if (spacing / 100 >= opts.minSpacing) return { levels, spacingPercent: spacing };
    } catch {
      // too many levels for the capital: try fewer
    }
  }
  return null;
}

export function suggestRange(
  price: number,
  grid: Pick<GridConfig, 'symbol' | 'capitalUsdt'>,
  filters: SymbolFilters,
  opts: SuggestOptions = DEFAULT_SUGGEST,
): RangeSuggestion {
  const lowerBound = nice(price * (1 - opts.halfWidth), filters.tickSize, 'down');
  const upperBound = nice(price * (1 + opts.halfWidth), filters.tickSize, 'up');
  const best = bestLevels({ ...grid, lowerBound, upperBound }, filters, opts);
  return { lowerBound, upperBound, levels: best?.levels ?? null, spacingPercent: best?.spacingPercent ?? null };
}
