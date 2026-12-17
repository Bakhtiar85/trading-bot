import { describe, expect, it } from 'vitest';
import type { SymbolFilters } from '../types';
import { atrFraction, bestLevels, suggestRange } from './suggest';

const paxg: SymbolFilters = {
  symbol: 'PAXGUSDT',
  baseAsset: 'PAXG',
  quoteAsset: 'USDT',
  tickSize: 0.01,
  stepSize: 0.0001,
  minQty: 0.0001,
  minNotional: 5,
};

describe('atrFraction', () => {
  it('averages the true range (including gaps from the previous close) as a fraction of price', () => {
    // Each day: range 20, no gaps, close 1000 -> ATR 20 / 1000 = 2%.
    const flat = Array.from({ length: 15 }, () => ({ high: 1010, low: 990, close: 1000 }));
    expect(atrFraction(flat, 14)).toBeCloseTo(0.02, 10);
    // A gap up: previous close 1000, day range 1050-1060 -> true range 60 for that day.
    const gap = [...flat.slice(0, 14), { high: 1060, low: 1050, close: 1055 }];
    expect(atrFraction(gap, 14)).toBeCloseTo((13 * 20 + 60) / 14 / 1055, 10);
  });

  it('needs period + 1 candles', () => {
    expect(atrFraction([{ high: 1, low: 1, close: 1 }], 14)).toBeNull();
  });
});

describe('suggestRange', () => {
  it('suggests +-8% around the price, rounded to easy numbers, with the most levels that fit', () => {
    const s = suggestRange(3668.5, { symbol: 'PAXGUSDT', capitalUsdt: 35 }, paxg);
    expect(s.lowerBound).toBe(3370); // 3374.6 rounded down to 3 significant figures
    expect(s.upperBound).toBe(3970); // 3961.9 rounded up
    expect(s.levels).toBeGreaterThanOrEqual(2);
    expect(s.spacingPercent).toBeGreaterThanOrEqual(1.5);
  });

  it('chooses fewer levels when capital is small, and none when nothing fits', () => {
    const grid = { symbol: 'PAXGUSDT', lowerBound: 3370, upperBound: 3970 };
    const big = bestLevels({ ...grid, capitalUsdt: 200 }, paxg);
    const small = bestLevels({ ...grid, capitalUsdt: 15 }, paxg);
    expect(big?.levels).toBeGreaterThan(small?.levels ?? 0);
    expect(bestLevels({ ...grid, capitalUsdt: 4 }, paxg)).toBeNull();
  });
});
