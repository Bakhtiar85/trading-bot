/**
 * The bot obeying the daily control sheet (RUN / HOLD / PAUSE / EXIT) against a fake exchange and
 * a fake sheet, and the hard safety rules still applying underneath every mode.
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ControlManager, localDate } from '../control';
import type { Exchange, OrderSnapshot } from '../exchange';
import { Notifier, type EmailContent } from '../notifications';
import { createInitialState, StateStore } from '../risk';
import type { Config, PersistedState, Side, SymbolFilters } from '../types';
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

describe('daily control modes', () => {
  let dir: string;
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(Date.UTC(2026, 11, 18, 6, 0));
    delete process.env.ANTHROPIC_API_KEY;
    dir = fs.mkdtempSync(path.join(os.tmpdir(), 'gridbot-control-'));
  });
  afterEach(() => {
    vi.useRealTimers();
    fs.rmSync(dir, { recursive: true, force: true });
  });

  /**
   * Range 50,000-70,000, $125 capital. Slot 0 has a working BUY at 50,000; slot 1 holds coins and
   * still needs its SELL at 60,000. `sheetRow` is today's [mode, reason], or null for no row.
   */
  function setup(opts: { mode: string | null; quote?: number; base?: number }) {
    const config: Config = {
      binance: { apiKey: 'k', apiSecret: 's', useTestnet: true, httpBase: 'http://unused' },
      grid: { symbol: 'BTCUSDT', lowerBound: 50000, upperBound: 70000, levels: 3, capitalUsdt: 125 },
      risk: { stopLossPercent: 15, breakoutPause: true, breakoutBelowAction: 'PAUSE', confirmChecks: 1 },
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
    let price = 57000;
    let mode = opts.mode;
    const base = opts.base ?? 0.0002;
    let btc = base;
    const open = new Map<string, { side: Side; price: number; qty: number }>();
    const snap = (id: string, o: { side: Side; price: number; qty: number }, status: string): OrderSnapshot => ({
      orderId: 1,
      clientOrderId: id,
      side: o.side,
      status,
      price: o.price,
      origQty: o.qty,
      executedQty: 0,
      cummulativeQuoteQty: 0,
    });
    open.set('gb-x-s0-1', { side: 'BUY', price: 50000, qty: 0.0002 });

    const ex = {
      getPrice: vi.fn(async () => price),
      getOpenOrders: vi.fn(async () => [...open].map(([id, o]) => snap(id, o, 'NEW'))),
      getOrder: vi.fn(async (): Promise<OrderSnapshot | null> => null),
      cancelOrder: vi.fn(async (_s: string, id: string) => {
        const o = open.get(id);
        if (!o) return null;
        open.delete(id);
        return snap(id, o, 'CANCELED');
      }),
      placeLimitOrder: vi.fn(async (p: { side: Side; quantity: number; price: number; clientOrderId: string }) => {
        const o = { side: p.side, price: p.price, qty: p.quantity };
        open.set(p.clientOrderId, o);
        return snap(p.clientOrderId, o, 'NEW');
      }),
      placeMarketOrder: vi.fn(async (p: { quantity: number; clientOrderId: string }): Promise<OrderSnapshot> => {
        btc -= p.quantity;
        return {
          orderId: 2,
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
      getOrderFees: vi.fn(async () => ({ base: 0, quote: 0, other: {} })),
      getBalances: vi.fn(async () => new Map([['BTC', { free: btc, locked: 0 }], ['USDT', { free: 200, locked: 0 }]])),
    };

    const control = new ControlManager(
      {
        readRows: async () => (mode === null ? [] : [[localDate(Date.now(), 'UTC'), mode, 'test reason']]),
      },
      { pollMs: 0, timeZone: 'UTC', defaultMode: 'HOLD', firstRow: 2 },
    );
    const sent: EmailContent[] = [];
    const bot = new GridBot(
      config,
      ex as unknown as Exchange,
      new StateStore(dir),
      new Notifier({ send: async (e) => void sent.push(e) }),
      control,
    );
    const state = createInitialState('fp', 'BTCUSDT', 125);
    state.ledger = { quote: opts.quote ?? 100, base, realizedTrades: 0 };
    state.gridPlaced = true;
    state.lastHeartbeatAt = new Date().toISOString();
    state.slots = [
      { index: 0, buyPrice: 50000, sellPrice: 55000, quantity: 0.0002, side: 'BUY', clientOrderId: 'gb-x-s0-1', orderId: 1 },
      { index: 1, buyPrice: 55000, sellPrice: 60000, quantity: 0.0002, side: 'SELL', clientOrderId: null, orderId: null, heldQuantity: 0.0002 },
    ];
    const internals = bot as unknown as { state: PersistedState; filters: SymbolFilters };
    internals.state = state;
    internals.filters = filters;

    return {
      ex,
      sent,
      state: () => internals.state,
      placed: () => ex.placeLimitOrder.mock.calls.map((c) => `${c[0].side}@${c[0].price}`),
      setMode: (m: string | null) => {
        mode = m;
      },
      tick: async (p = price) => {
        price = p;
        const done = bot.tick();
        await vi.runAllTimersAsync();
        await done;
      },
    };
  }

  it('RUN: normal grid, places the missing sell and keeps the buy', async () => {
    const h = setup({ mode: 'RUN' });
    await h.tick();
    expect(h.placed()).toEqual(['SELL@60000']);
    expect(h.ex.cancelOrder).not.toHaveBeenCalled();
  });

  it('HOLD: cancels working buys but still places sells, so profits can be taken', async () => {
    const h = setup({ mode: 'HOLD' });
    await h.tick();
    expect(h.ex.cancelOrder).toHaveBeenCalledWith('BTCUSDT', 'gb-x-s0-1');
    expect(h.placed()).toEqual(['SELL@60000']);
    expect(h.state().slots[0]?.clientOrderId).toBeNull();
    expect(h.state().status).toBe('RUNNING');
  });

  it('switching back from HOLD to RUN re-places the buy', async () => {
    const h = setup({ mode: 'HOLD' });
    await h.tick();
    h.setMode('RUN');
    await h.tick();
    expect(h.placed()).toEqual(['SELL@60000', 'BUY@50000']);
  });

  it('PAUSE: no orders at all, coins kept', async () => {
    const h = setup({ mode: 'PAUSE' });
    await h.tick();
    await h.tick();
    expect(h.ex.cancelOrder).toHaveBeenCalledWith('BTCUSDT', 'gb-x-s0-1');
    expect(h.placed()).toEqual([]);
    expect(h.ex.placeMarketOrder).not.toHaveBeenCalled();
    expect(h.state().ledger.base).toBeCloseTo(0.0002, 10);
  });

  it('EXIT: sells everything and stops, with an email naming the sheet', async () => {
    const h = setup({ mode: 'EXIT' });
    await h.tick();
    expect(h.ex.placeMarketOrder).toHaveBeenCalledTimes(1);
    expect(h.state().status).toBe('STOPPED');
    expect(h.state().haltKind).toBe('MANUAL_EXIT');
    expect(h.state().ledger.base).toBe(0);
    expect(h.sent.some((e) => e.subject.includes('EXIT from your control sheet'))).toBe(true);
  });

  it('missing row: safe default HOLD, and a warning email', async () => {
    const h = setup({ mode: null });
    await h.tick();
    expect(h.placed()).toEqual(['SELL@60000']);
    expect(h.ex.cancelOrder).toHaveBeenCalledWith('BTCUSDT', 'gb-x-s0-1');
    expect(h.sent.some((e) => e.subject.includes('no valid entry, using HOLD'))).toBe(true);
  });

  it('an unknown word in the sheet is never obeyed: default HOLD applies', async () => {
    const h = setup({ mode: 'BUY EVERYTHING' });
    await h.tick();
    expect(h.ex.placeMarketOrder).not.toHaveBeenCalled();
    expect(h.placed()).toEqual(['SELL@60000']);
  });

  it('the stop-loss still fires while the sheet says PAUSE', async () => {
    // 10 USDT + 0.0018 BTC: 112.6 at 57,000, but 101.8 at 51,000 = 18.6% below 125 capital.
    const h = setup({ mode: 'PAUSE', quote: 10, base: 0.0018 });
    await h.tick(57000);
    expect(h.state().status).toBe('RUNNING');
    await h.tick(51000);
    expect(h.state().status).toBe('STOPPED');
    expect(h.state().haltKind).toBe('STOP_LOSS');
    expect(h.ex.placeMarketOrder).toHaveBeenCalledTimes(1);
  });

  it('mode changes are emailed once, not on every check', async () => {
    const h = setup({ mode: 'RUN' });
    await h.tick();
    await h.tick();
    h.setMode('HOLD');
    await h.tick();
    await h.tick();
    const notices = h.sent.filter((e) => e.subject.includes('Control mode'));
    expect(notices.map((e) => e.subject)).toEqual([
      expect.stringContaining('Control mode RUN'),
      expect.stringContaining('Control mode HOLD'),
    ]);
  });
});
