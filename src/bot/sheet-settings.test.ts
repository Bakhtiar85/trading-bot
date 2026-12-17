/**
 * Grid settings from the control sheet (columns D-H) against a fake exchange and fake sheet:
 * validated, kept pending while coins are held, started as a fresh session when safe, and never
 * allowed to exceed the .env ceilings.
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

type Row = [string, ...unknown[]]; // [mode, reason, lower, upper, levels, capital, stop]

describe('grid settings from the control sheet', () => {
  let dir: string;
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(Date.UTC(2026, 11, 18, 6, 0));
    delete process.env.ANTHROPIC_API_KEY;
    dir = fs.mkdtempSync(path.join(os.tmpdir(), 'gridbot-sheet-'));
  });
  afterEach(() => {
    vi.useRealTimers();
    fs.rmSync(dir, { recursive: true, force: true });
  });

  /** .env: range 50,000-70,000, 3 levels, capital ceiling 125, stop-loss 15. Price 60,000. */
  function setup(opts: { row: Row; base?: number; status?: PersistedState['status'] }) {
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
    const price = 60000;
    let row = opts.row;
    const base = opts.base ?? 0;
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
    open.set('gb-old-s0-1', { side: 'BUY', price: 50000, qty: 0.0007 });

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
      placeMarketOrder: vi.fn(async (p: { side: Side; quantity: number; clientOrderId: string }): Promise<OrderSnapshot> => {
        btc += p.side === 'BUY' ? p.quantity : -p.quantity;
        return {
          orderId: 2,
          clientOrderId: p.clientOrderId,
          side: p.side,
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
      getDailyCandles: vi.fn(async () => Array.from({ length: 31 }, () => ({ high: 61000, low: 59000, close: 60000 }))),
    };
    const control = new ControlManager(
      { readRows: async () => [[localDate(Date.now(), 'UTC'), ...row]] },
      { pollMs: 0, timeZone: 'UTC', defaultMode: 'HOLD', firstRow: 2 },
    );
    const sent: EmailContent[] = [];
    const store = new StateStore(dir);
    const bot = new GridBot(config, ex as unknown as Exchange, store, new Notifier({ send: async (e) => void sent.push(e) }), control);

    const state = createInitialState('fp', 'BTCUSDT', 125);
    state.grid = { ...config.grid };
    state.stopLossPercent = 15;
    state.ledger = { quote: 125, base, realizedTrades: 0 };
    state.gridPlaced = true;
    state.status = opts.status ?? 'RUNNING';
    state.liquidationComplete = true;
    state.lastHeartbeatAt = new Date().toISOString();
    state.slots = [
      { index: 0, buyPrice: 50000, sellPrice: 60000, quantity: 0.0007, side: 'BUY', clientOrderId: 'gb-old-s0-1', orderId: 1 },
      { index: 1, buyPrice: 60000, sellPrice: 70000, quantity: 0.0007, side: 'BUY', clientOrderId: null, orderId: null },
    ];
    store.save(state);
    const internals = bot as unknown as { state: PersistedState; filters: SymbolFilters };
    internals.state = state;
    internals.filters = filters;

    return {
      bot,
      ex,
      sent,
      state: () => internals.state,
      subjects: () => sent.map((e) => e.subject),
      archived: () => fs.readdirSync(dir).filter((f) => /^state-.*\.json$/.test(f)),
      setRow: (r: Row) => {
        row = r;
      },
      tick: async () => {
        const done = bot.tick();
        await vi.runAllTimersAsync();
        await done;
      },
    };
  }

  const NEW: Row = ['RUN', 'new range', 55000, 66000, 4, 100, 10];

  it('flat bot: starts a fresh session with the sheet grid and places it', async () => {
    const h = setup({ row: NEW });
    const oldSession = h.state().sessionId;
    await h.tick();

    expect(h.state().sessionId).not.toBe(oldSession);
    expect(h.state().grid).toMatchObject({ lowerBound: 55000, upperBound: 66000, levels: 4, capitalUsdt: 100 });
    expect(h.state().stopLossPercent).toBe(10);
    expect(h.state().pendingGrid).toBeUndefined();
    expect(h.archived()).toHaveLength(1);
    expect(h.ex.cancelOrder).toHaveBeenCalledWith('BTCUSDT', 'gb-old-s0-1');
    // The new grid is placed on the same check (today is RUN): buys below 60,000, sells above.
    expect(h.state().gridPlaced).toBe(true);
    expect(h.ex.placeLimitOrder.mock.calls.map((c) => `${c[0].side}@${c[0].price}`)).toContain('BUY@55000');
    expect(h.subjects().some((s) => s.includes('New grid started from your control sheet'))).toBe(true);
  });

  it('holding coins: the change waits (once-only email) and the status explains why', async () => {
    const h = setup({ row: NEW, base: 0.001 });
    const session = h.state().sessionId;
    await h.tick();
    await h.tick();

    expect(h.state().sessionId).toBe(session);
    expect(h.state().pendingGrid?.grid.lowerBound).toBe(55000);
    expect(h.bot.snapshot().pendingGrid).toMatch(/holds no BTC/);
    expect(h.subjects().filter((s) => s.includes('Grid change requested'))).toHaveLength(1);
  });

  it('a later blank row keeps the pending change; typing the current values cancels it', async () => {
    const h = setup({ row: NEW, base: 0.001 });
    await h.tick();
    h.setRow(['RUN', 'no change today']);
    await h.tick();
    expect(h.state().pendingGrid).toBeDefined();
    h.setRow(['RUN', 'back to current', 50000, 70000, 3, 125, 15]);
    await h.tick();
    expect(h.state().pendingGrid).toBeUndefined();
  });

  it('never exceeds the .env capital ceiling: the change is ignored with one warning', async () => {
    const h = setup({ row: ['RUN', '', 55000, 66000, 4, 3500] });
    await h.tick();
    await h.tick();
    expect(h.state().pendingGrid).toBeUndefined();
    expect(h.state().grid?.capitalUsdt).toBe(125);
    const warnings = h.sent.filter((e) => e.subject.includes('grid settings ignored'));
    expect(warnings).toHaveLength(1);
    expect(warnings[0]?.text).toMatch(/above your \.env ceiling/);
  });

  it('the sheet can only tighten the stop-loss', async () => {
    const h = setup({ row: ['RUN', '', '', '', '', '', 25] });
    await h.tick();
    expect(h.state().pendingGrid).toBeUndefined();
    expect(h.sent.some((e) => /can only tighten/.test(e.text))).toBe(true);
  });

  it('rejects an impossible range (lower above upper) without touching the grid', async () => {
    const h = setup({ row: ['RUN', '', 70000, 55000] });
    await h.tick();
    expect(h.state().pendingGrid).toBeUndefined();
    expect(h.sent.some((e) => /must be above Lower/.test(e.text))).toBe(true);
  });

  it('after a stop: unchanged values keep it stopped; a new grid typed in the sheet resumes it', async () => {
    const h = setup({ row: ['RUN', 'still stopped'], status: 'STOPPED' });
    const session = h.state().sessionId;
    await h.tick();
    expect(h.state().status).toBe('STOPPED');
    expect(h.state().sessionId).toBe(session);

    h.setRow(NEW);
    await h.tick();
    expect(h.state().sessionId).not.toBe(session);
    expect(h.state().status).toBe('RUNNING');
    expect(h.state().grid?.lowerBound).toBe(55000);
  });

  it('includes a daily range suggestion in the status', async () => {
    const h = setup({ row: ['RUN', ''] });
    await h.tick();
    expect(h.bot.snapshot().suggestion).toMatchObject({ lowerBound: 55200, upperBound: 64800, basedOnPrice: 60000 });
  });
});
