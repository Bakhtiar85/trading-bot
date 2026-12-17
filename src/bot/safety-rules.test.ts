/**
 * Live-bot safety rules against a fake exchange: CONFIRM_CHECKS (a one-check price spike must not
 * trigger anything) and BREAKOUT_BELOW_ACTION=SELL (a confirmed break below the range sells).
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Exchange, OrderSnapshot } from '../exchange';
import { Notifier, type EmailContent } from '../notifications';
import { createInitialState, StateStore } from '../risk';
import type { Config, PersistedState, RiskConfig, SymbolFilters } from '../types';
import { GridBot } from './index';

const filters: SymbolFilters = {
  symbol: 'BTCUSDT',
  baseAsset: 'BTC',
  quoteAsset: 'USDT',
  tickSize: 0.01,
  stepSize: 0.00001,
  minQty: 0.00001,
  minNotional: 5,
};

interface Harness {
  bot: GridBot;
  state: () => PersistedState;
  sells: () => number;
  sent: EmailContent[];
  tick: (price: number) => Promise<void>;
}

describe('live safety rules', () => {
  let dir: string;
  beforeEach(() => {
    vi.useFakeTimers();
    delete process.env.ANTHROPIC_API_KEY;
    dir = fs.mkdtempSync(path.join(os.tmpdir(), 'gridbot-safety-'));
  });
  afterEach(() => {
    vi.useRealTimers();
    fs.rmSync(dir, { recursive: true, force: true });
  });

  /** Range 50,000-70,000 with $125 capital; the bot holds `base` BTC and `quote` USDT. */
  function setup(risk: Partial<RiskConfig>, quote: number, base: number): Harness {
    const config: Config = {
      binance: { apiKey: 'k', apiSecret: 's', useTestnet: true, httpBase: 'http://unused' },
      grid: { symbol: 'BTCUSDT', lowerBound: 50000, upperBound: 70000, levels: 5, capitalUsdt: 125 },
      risk: { stopLossPercent: 15, breakoutPause: true, breakoutBelowAction: 'PAUSE', confirmChecks: 2, ...risk },
      checkIntervalSeconds: 60,
      heartbeatIntervalHours: 24,
      statusPage: null,
      controlSheet: null,
      anthropicApiKey: null,
      smtp: null,
      logLevel: 'error',
      dataDir: dir,
      logDir: dir,
    };
    let price = 60000;
    let btc = base;
    const ex = {
      getPrice: vi.fn(async () => price),
      getOpenOrders: vi.fn(async (): Promise<OrderSnapshot[]> => []),
      cancelOrder: vi.fn(async (): Promise<OrderSnapshot | null> => null),
      getOrder: vi.fn(async (): Promise<OrderSnapshot | null> => null),
      getOrderFees: vi.fn(async () => ({ base: 0, quote: 0, other: {} })),
      getBalances: vi.fn(async () => new Map([['BTC', { free: btc, locked: 0 }], ['USDT', { free: quote, locked: 0 }]])),
      placeMarketOrder: vi.fn(async (p: { quantity: number; clientOrderId: string }): Promise<OrderSnapshot> => {
        btc -= p.quantity;
        return {
          orderId: 1,
          clientOrderId: p.clientOrderId,
          side: 'SELL',
          status: 'FILLED',
          price: 0,
          origQty: p.quantity,
          executedQty: p.quantity,
          cummulativeQuoteQty: p.quantity * price,
          fees: { base: 0, quote: 0, other: {} },
        };
      }),
    };
    const sent: EmailContent[] = [];
    const bot = new GridBot(config, ex as unknown as Exchange, new StateStore(dir), new Notifier({ send: async (e) => void sent.push(e) }));
    const state = createInitialState('fp', 'BTCUSDT', 125);
    state.ledger = { quote, base, realizedTrades: 0 };
    state.gridPlaced = true;
    state.lastHeartbeatAt = new Date().toISOString();
    const internals = bot as unknown as { state: PersistedState; filters: SymbolFilters };
    internals.state = state;
    internals.filters = filters;

    return {
      bot,
      state: () => internals.state,
      sells: () => ex.placeMarketOrder.mock.calls.length,
      sent,
      tick: async (p: number) => {
        price = p;
        const done = bot.tick();
        await vi.runAllTimersAsync();
        await done;
      },
    };
  }

  // 100 USDT + 0.0005 BTC: at ~49,000 equity is ~124.5 (no stop-loss), but below the 50,000 range.
  it('ignores a one-check spike below the range', async () => {
    const h = setup({ breakoutBelowAction: 'SELL' }, 100, 0.0005);
    await h.tick(49000);
    await h.tick(60000);
    expect(h.sells()).toBe(0);
    expect(h.state().status).toBe('RUNNING');
  });

  it('BREAKOUT_BELOW_ACTION=SELL: a confirmed break below sells everything and stops', async () => {
    const h = setup({ breakoutBelowAction: 'SELL' }, 100, 0.0005);
    await h.tick(49000);
    expect(h.sells()).toBe(0); // waiting for confirmation
    await h.tick(48900);
    expect(h.sells()).toBe(1);
    expect(h.state().status).toBe('STOPPED');
    expect(h.state().haltKind).toBe('BREAKOUT_EXIT');
    expect(h.state().liquidationComplete).toBe(true);
    expect(h.state().ledger.base).toBe(0);
    expect(h.sent.some((e) => e.subject.includes('fell below the grid range'))).toBe(true);
  });

  it('BREAKOUT_BELOW_ACTION=PAUSE keeps the old behaviour: pause and keep the coins', async () => {
    const h = setup({ breakoutBelowAction: 'PAUSE' }, 100, 0.0005);
    await h.tick(49000);
    await h.tick(48900);
    expect(h.sells()).toBe(0);
    expect(h.state().status).toBe('PAUSED');
    expect(h.state().ledger.base).toBeCloseTo(0.0005, 10);
  });

  // 40 USDT + 0.001 BTC at 60,000 = 100 vs 125 capital: 20% drawdown, past the 15% stop-loss.
  it('the stop-loss also waits for confirmation, and a spike that recovers sells nothing', async () => {
    const spike = setup({}, 40, 0.001);
    await spike.tick(60000);
    await spike.tick(69000); // equity back to 109: drawdown 12.8%, under the stop
    expect(spike.sells()).toBe(0);
    expect(spike.state().status).toBe('RUNNING');

    const real = setup({}, 40, 0.001);
    await real.tick(60000);
    await real.tick(59900);
    expect(real.sells()).toBe(1);
    expect(real.state().status).toBe('STOPPED');
    expect(real.state().haltKind).toBe('STOP_LOSS');
  });
});
