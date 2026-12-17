/**
 * Main orchestration loop. Each tick:
 *   1. fetch the price
 *   2. (RUNNING) detect filled orders, update the ledger, flip filled slots to the opposite side
 *   3. evaluate the hard-coded risk rules and act on them (stop-loss / breakout pause)
 *   4. (RUNNING) place any missing grid orders
 *   5. send the heartbeat email when due
 *
 * Ordering guarantees:
 *   - A halt (PAUSED/STOPPED) is persisted to disk BEFORE any exchange action and BEFORE any
 *     notification, so a crash mid-way can never leave the bot thinking it may trade.
 *   - Notifications (email/Claude) run only after the protective action has been attempted and
 *     can never block or fail it.
 *   - Nothing in this file ever sets status back to RUNNING. A new RUNNING session only starts
 *     when the grid config fingerprint changes and the process restarts (see prepareState).
 */
import { configFingerprint } from '../config';
import { ControlDecision, ControlManager, ControlMode } from '../control';
import { Exchange, isUnknownOutcome, OrderFees, OrderSnapshot } from '../exchange';
import {
  computeGridPlan,
  ESTIMATED_FEE_RATE,
  gridSpacingPercent,
  initialBuyQuantity,
  initialSides,
  isSpacingProfitable,
  roundToStep,
} from '../grid';
import { atrFraction, suggestRange } from '../grid/suggest';
import { errorMessage, logger } from '../logger';
import { ConnectivityEvent, Notifier } from '../notifications';
import {
  checkLedgerAgainstAccount,
  computeDrawdownPercent,
  computeEquity,
  createInitialState,
  evaluateRisk,
  StateStore,
} from '../risk';
import type {
  BotStatus,
  Config,
  GridConfig,
  RiskConfig,
  HealthReport,
  IncidentContext,
  IncidentType,
  OrderState,
  PersistedState,
  RiskDecision,
  Side,
  StatusSnapshot,
  SymbolFilters,
} from '../types';

const TERMINAL_ORDER_STATUSES = new Set(['FILLED', 'CANCELED', 'EXPIRED', 'REJECTED', 'EXPIRED_IN_MATCH']);
const FAILURE_ALERT_THRESHOLD = 5;
const STATUS_LOG_INTERVAL_MS = 30 * 60_000;
const LEDGER_CHECK_INTERVAL_MS = 10 * 60_000;

/** A grid plus the stop-loss that goes with it (what a control-sheet change can set). */
interface GridChange {
  grid: GridConfig;
  stopLossPercent: number;
}

function sameChange(a: GridChange, b: GridChange): boolean {
  return (
    a.grid.lowerBound === b.grid.lowerBound &&
    a.grid.upperBound === b.grid.upperBound &&
    a.grid.levels === b.grid.levels &&
    a.grid.capitalUsdt === b.grid.capitalUsdt &&
    a.stopLossPercent === b.stopLossPercent
  );
}

function describeGrid(g: GridConfig, stopLossPercent: number): string {
  return `${g.lowerBound}-${g.upperBound}, ${g.levels} levels, ${g.capitalUsdt} USDT, stop-loss ${stopLossPercent}%`;
}

type HaltKind = NonNullable<PersistedState['haltKind']>;
const HALT_LABELS: Record<HaltKind, string> = {
  STOP_LOSS: 'stop-loss',
  BREAKOUT_EXIT: 'breakout exit',
  MANUAL_EXIT: 'manual exit',
};

const sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

async function retry<T>(label: string, fn: () => Promise<T>, attempts = 5, delayMs = 3_000): Promise<T> {
  let lastErr: unknown;
  for (let i = 1; i <= attempts; i++) {
    try {
      return await fn();
    } catch (err) {
      lastErr = err;
      logger.warn(`${label} failed (attempt ${i}/${attempts})`, { error: errorMessage(err) });
      if (i < attempts) await sleep(delayMs * i);
    }
  }
  throw lastErr;
}

export class GridBot {
  private state!: PersistedState;
  private filters!: SymbolFilters;
  private lastPrice: number | null = null;
  private readonly startedAt = Date.now();
  private stopRequested = false;
  private wake: (() => void) | null = null;
  private loopDone: Promise<void> | null = null;
  private consecutiveFailures = 0;
  private failureAlertSent = false;
  private failureStreakStartedAt: string | null = null;
  private lastFailureMessage: string | null = null;
  private lastTickOkAt: number | null = null;
  private lastTickAttemptAt: number | null = null;
  private lastStatusLogAt = 0;
  private lastLedgerCheckAt = 0;
  /** Current daily control mode and the last decision seen (for change detection and display). */
  private controlMode: ControlMode = 'RUN';
  private controlKey: string | null = null;
  private lastControl: ControlDecision | null = null;
  /** Why a pending sheet grid change hasn't started yet, and the last sheet problem emailed. */
  private pendingBlocker: string | null = null;
  private lastSettingsIssue: string | null = null;
  /** Today's range suggestion (see refreshSuggestion). */
  private suggestion: NonNullable<StatusSnapshot['suggestion']> | null = null;
  private suggestionDay = '';
  private suggestionTriedAt = Number.NEGATIVE_INFINITY;
  /** Consecutive checks the current pause/sell rule has triggered on (see CONFIRM_CHECKS). */
  private riskStreak: { key: string; count: number } | null = null;
  private ledgerMismatches = 0;
  private ledgerAlertSent = false;

  constructor(
    private readonly config: Config,
    private readonly exchange: Exchange,
    private readonly store: StateStore,
    private readonly notifier: Notifier,
    /** Daily control sheet; disabled (always RUN) unless one is configured. */
    private readonly control: ControlManager = new ControlManager(null, {
      pollMs: 0,
      timeZone: 'UTC',
      defaultMode: 'HOLD',
      firstRow: 1,
    }),
  ) {}

  get symbol(): string {
    return this.config.grid.symbol;
  }

  /** The grid this session trades: from .env, or from your control sheet if a sheet change started the session. */
  private get activeGrid(): GridConfig {
    return this.state?.grid ?? this.config.grid;
  }

  /** Risk rules for this session: .env, with the session's stop-loss (the sheet may only tighten it). */
  private get activeRisk(): RiskConfig {
    return { ...this.config.risk, stopLossPercent: this.state?.stopLossPercent ?? this.config.risk.stopLossPercent };
  }

  // ---------------------------------------------------------------------------------------------
  // Startup
  // ---------------------------------------------------------------------------------------------

  async start(): Promise<void> {
    const { grid } = this.config;
    logger.info('Starting grid bot', {
      symbol: grid.symbol,
      range: `${grid.lowerBound}-${grid.upperBound}`,
      levels: grid.levels,
      capital: grid.capitalUsdt,
      testnet: this.config.binance.useTestnet,
    });

    await retry('Binance ping', () => this.exchange.ping());
    await this.checkApiKeyPermissions();
    this.filters = await retry('Load symbol filters', () => this.exchange.getSymbolFilters(grid.symbol));

    const crashedLastRun = await this.prepareState();

    // Validate the grid this session trades (from .env, or from your sheet) against the exchange
    // minimums up-front (throws GridError on a bad config).
    const active = this.activeGrid;
    const fromEnv: GridChange = { grid, stopLossPercent: this.config.risk.stopLossPercent };
    if (!sameChange({ grid: active, stopLossPercent: this.activeRisk.stopLossPercent }, fromEnv)) {
      logger.info('Session grid set from your control sheet', {
        range: `${active.lowerBound}-${active.upperBound}`,
        levels: active.levels,
        capital: active.capitalUsdt,
        stopLoss: this.activeRisk.stopLossPercent,
      });
    }
    const plan = computeGridPlan(active, this.filters);
    if (!isSpacingProfitable(plan)) {
      logger.warn(
        `Grid spacing ${gridSpacingPercent(plan).toFixed(3)}% is below the round-trip fee ` +
          `(~${(ESTIMATED_FEE_RATE * 200).toFixed(2)}%); trades will likely lose money. Consider fewer levels.`,
      );
    }
    const price = await retry('Fetch price', () => this.exchange.getPrice(grid.symbol));
    this.lastPrice = price;

    if (crashedLastRun) await this.reportCrashRestart(price);

    // Recorded without an email: the "Started" email below already shows the control mode.
    const control = await this.control.get();
    this.noteControl(control, false);

    if (this.state.status === 'RUNNING') {
      if (control.mode === 'EXIT') {
        await this.haltAndLiquidate(price, this.manualExitReason(control), 'MANUAL_EXIT');
      } else if (!this.state.gridPlaced) {
        // The initial market buy is a new purchase: only on a RUN day.
        if (control.mode === 'RUN') await this.initializeGrid(price);
        else logger.info(`Control mode is ${control.mode}; the grid will be placed on the first RUN check`);
      }
    } else {
      logger.warn(`Bot is ${this.state.status} (${this.state.statusReason ?? 'no reason recorded'}). ` +
        'It will not trade. Change the grid settings in .env and restart to start a new session.');
      // Make sure nothing from this session is still working on the exchange.
      await this.cancelAllGridOrders();
    }

    await this.refreshSuggestion(price);
    await this.notifier.status('Started', this.snapshot());
    this.state.lastHeartbeatAt = new Date().toISOString();
    this.save();

    this.loopDone = this.runLoop();
  }

  /** Refuse to run on mainnet with a key that can withdraw funds. */
  private async checkApiKeyPermissions(): Promise<void> {
    if (this.config.binance.useTestnet) return;
    let restrictions;
    try {
      restrictions = await this.exchange.getKeyRestrictions();
    } catch (err) {
      logger.warn('Could not verify API key permissions; make sure withdrawals are DISABLED on this key', {
        error: errorMessage(err),
      });
      return;
    }
    if (restrictions?.enableWithdrawals) {
      throw new Error(
        'This Binance API key has WITHDRAWAL permission enabled. Refusing to run. ' +
          'Edit the key on Binance and disable withdrawals (only "Enable Spot & Margin Trading" is needed).',
      );
    }
    if (restrictions && !restrictions.enableSpotAndMarginTrading) {
      throw new Error('This Binance API key does not have spot trading permission enabled.');
    }
  }

  /**
   * Load persisted state, or start a new session if there is none / the grid config changed.
   * Returns true if the previous process did not shut down cleanly.
   */
  private async prepareState(): Promise<boolean> {
    const fingerprint = configFingerprint(this.config);
    const existing = this.store.load();
    let crashed = false;

    if (existing && existing.configFingerprint === fingerprint) {
      this.state = existing;
      crashed = existing.running;
      logger.info(`Resuming session ${existing.sessionId} (status ${existing.status})`);
    } else {
      if (existing) {
        logger.warn(`Grid config changed since session ${existing.sessionId} (${existing.status}); starting a new session`);
        if (existing.symbol === this.symbol) {
          // Cancel whatever the old session left working. Coins it held stay in the account but
          // are not managed by the new session.
          this.state = existing;
          await this.cancelAllGridOrders();
        } else {
          logger.warn(
            `Previous session traded ${existing.symbol}; cancel any of its open orders (ids starting ` +
              `"gb-${existing.sessionId}-") manually on Binance`,
          );
        }
        const archived = this.store.archive(existing);
        logger.info(`Previous session state archived to ${archived}`);
      }
      this.state = createInitialState(fingerprint, this.symbol, this.config.grid.capitalUsdt);
      this.state.grid = { ...this.config.grid };
      this.state.stopLossPercent = this.config.risk.stopLossPercent;
      logger.info(`New session ${this.state.sessionId}`);
    }

    this.state.running = true;
    this.save();
    return crashed;
  }

  private async reportCrashRestart(price: number): Promise<void> {
    const prev = this.state.lastCrash;
    logger.warn('Previous run did not shut down cleanly; reporting crash restart', { lastCrash: prev });
    const ctx = this.incidentContext('CRASH_RESTART', price, [
      'The bot process stopped unexpectedly and was restarted automatically',
      `Resumed from saved state with status ${this.state.status}`,
      this.state.status === 'RUNNING'
        ? 'Existing grid orders are being re-checked and any fills while it was down will be processed'
        : 'The bot remains halted and will not trade',
    ]);
    if (prev) ctx.errorMessage = `${prev.message} (at ${prev.at})`;
    this.state.lastCrash = null;
    this.save();
    await this.notifier.incident(ctx);
  }

  /** First-time setup: buy the coins needed for sell-side slots, then mark the grid as placed. */
  private async initializeGrid(price: number): Promise<void> {
    const grid = this.activeGrid;

    if (price < grid.lowerBound || price > grid.upperBound) {
      await this.pause(price, `Price ${price} was outside the grid range at start; no orders were placed`, [
        'Did not place any grid orders because the price is outside the configured range',
      ]);
      return;
    }

    if (this.state.slots.length === 0) {
      // Do every check before touching state: the slots and the initial-buy record must be
      // committed together, or a crash in between could skip the initial buy on restart.
      const balances = await this.exchange.getBalances();
      const freeQuote = balances.get(this.filters.quoteAsset)?.free ?? 0;
      if (freeQuote < grid.capitalUsdt) {
        throw new Error(
          `Insufficient ${this.filters.quoteAsset}: need ${grid.capitalUsdt}, have ${freeQuote} free. ` +
            'Lower CAPITAL_ALLOCATION_USDT or fund the account.',
        );
      }

      const plan = computeGridPlan(grid, this.filters);
      const sides = initialSides(plan, price);
      const qty = initialBuyQuantity(plan, sides, this.filters.stepSize);
      this.state.initialBuy = qty > 0 ? { clientOrderId: this.newClientOrderId('init'), quantity: qty, done: false } : null;
      this.state.slots = plan.slots.map((slot, i) => ({
        ...slot,
        side: sides[i] ?? 'BUY',
        clientOrderId: null,
        orderId: null,
      }));
      this.save();
      logger.info('Grid planned', {
        buySlots: sides.filter((s) => s === 'BUY').length,
        sellSlots: sides.filter((s) => s === 'SELL').length,
        initialBuyQty: qty,
      });
    }

    const init = this.state.initialBuy;
    if (init && !init.done) {
      // The id was persisted before sending, so after a crash we can tell whether it went through.
      let snap = await this.exchange.getOrder(this.symbol, init.clientOrderId);
      if (!snap) {
        logger.info(`Market-buying ${init.quantity} ${this.filters.baseAsset} for sell-side grid slots`);
        snap = await this.exchange.placeMarketOrder({
          filters: this.filters,
          side: 'BUY',
          quantity: init.quantity,
          clientOrderId: init.clientOrderId,
        });
      }
      const received = this.applyExecution('BUY', snap.executedQty, snap.cummulativeQuoteQty, await this.feesFor(snap));
      if (received !== null && snap.executedQty > 0) {
        // Share what actually arrived across the sell-side slots, in proportion to what each bought.
        const ratio = received / snap.executedQty;
        for (const slot of this.state.slots) if (slot.side === 'SELL') slot.heldQuantity = slot.quantity * ratio;
      }
      init.done = true;
      this.save();
    }

    this.state.gridPlaced = true;
    this.save();
    await this.ensureOrders();
  }

  // ---------------------------------------------------------------------------------------------
  // Main loop
  // ---------------------------------------------------------------------------------------------

  private async runLoop(): Promise<void> {
    while (!this.stopRequested) {
      try {
        await this.tick();
        this.lastTickOkAt = Date.now();
        await this.onTickRecovered();
      } catch (err) {
        await this.onTickFailed(err);
      }
      this.lastTickAttemptAt = Date.now();
      this.maybeLogStatus();
      await new Promise<void>((resolve) => {
        const timer = setTimeout(resolve, this.config.checkIntervalSeconds * 1000);
        this.wake = () => {
          clearTimeout(timer);
          resolve();
        };
      });
      this.wake = null;
    }
  }

  private async onTickFailed(err: unknown): Promise<void> {
    this.consecutiveFailures++;
    this.lastFailureMessage = errorMessage(err);
    if (this.consecutiveFailures === 1) this.failureStreakStartedAt = new Date().toISOString();
    logger.error('Tick failed', { error: this.lastFailureMessage, consecutive: this.consecutiveFailures });
    if (this.consecutiveFailures >= FAILURE_ALERT_THRESHOLD && !this.failureAlertSent) {
      this.failureAlertSent = true;
      await this.notifier.connectivity(this.connectivityEvent('LOST'));
    }
  }

  private async onTickRecovered(): Promise<void> {
    if (this.consecutiveFailures === 0) return;
    logger.info('Checks recovered', { failures: this.consecutiveFailures, since: this.failureStreakStartedAt });
    // Only announce recovery for streaks we alerted about; short blips stay log-only.
    if (this.failureAlertSent) await this.notifier.connectivity(this.connectivityEvent('RESTORED'));
    this.consecutiveFailures = 0;
    this.failureAlertSent = false;
    this.failureStreakStartedAt = null;
  }

  private connectivityEvent(kind: 'LOST' | 'RESTORED'): ConnectivityEvent {
    return {
      kind,
      failures: this.consecutiveFailures,
      since: this.failureStreakStartedAt ?? new Date().toISOString(),
      lastError: this.lastFailureMessage ?? 'unknown',
      testnet: this.config.binance.useTestnet,
      symbol: this.symbol,
    };
  }

  /**
   * Successful ticks are otherwise silent, so without this a dead process and a quiet market look
   * the same in the log. One line every STATUS_LOG_INTERVAL_MS shows the bot was alive.
   */
  private maybeLogStatus(): void {
    if (Date.now() - this.lastStatusLogAt < STATUS_LOG_INTERVAL_MS) return;
    this.lastStatusLogAt = Date.now();
    const s = this.snapshot();
    logger.info('Still running', {
      status: s.status,
      price: s.price,
      equity: s.equityUsdt === null ? null : Number(s.equityUsdt.toFixed(2)),
      drawdownPct: s.drawdownPercent === null ? null : Number(s.drawdownPercent.toFixed(2)),
      workingOrders: s.workingOrders,
      consecutiveFailures: this.consecutiveFailures,
    });
  }

  async tick(): Promise<void> {
    const price = await this.exchange.getPrice(this.symbol);
    this.lastPrice = price;

    if (this.state.status === 'RUNNING') {
      try {
        await this.syncOrders();
      } catch (err) {
        // Keep going: risk rules must still run on the last known ledger.
        logger.error('Order sync failed', { error: errorMessage(err) });
      }
    }

    // Your daily decision from the control sheet (re-read at most every CONTROL_POLL_MINUTES).
    let liquidatedThisCheck = false;
    const control = await this.control.get();
    await this.noteControl(control, true);
    if (control.mode === 'EXIT' && this.state.status !== 'STOPPED') {
      await this.haltAndLiquidate(price, this.manualExitReason(control), 'MANUAL_EXIT');
      liquidatedThisCheck = true;
    }
    // Grid values typed in the sheet (columns D-H): validated, then started as a fresh session
    // once it's safe (no coins held, price inside the new range, enough USDT).
    await this.handleSheetSettings(control);
    if (!liquidatedThisCheck) await this.maybeApplyPending(control, price);

    // The hard safety rules always run, whatever the control mode.
    const decision = evaluateRisk({
      price,
      ledger: this.state.ledger,
      grid: this.activeGrid,
      risk: this.activeRisk,
      status: this.state.status,
      breakoutAlertActive: this.state.breakoutAlertActive,
    });

    if (decision.action === 'NONE') {
      this.riskStreak = null;
      if (this.state.breakoutAlertActive && price >= this.activeGrid.lowerBound && price <= this.activeGrid.upperBound) {
        logger.info('Price is back inside the grid range');
        this.state.breakoutAlertActive = false;
        this.save();
      }
    } else if (this.confirmed(decision, price)) {
      switch (decision.action) {
        case 'STOP_LOSS':
          await this.haltAndLiquidate(
            price,
            `Drawdown ${decision.drawdownPercent.toFixed(2)}% exceeded stop-loss ${this.activeRisk.stopLossPercent}%`,
            'STOP_LOSS',
            decision.drawdownPercent,
          );
          liquidatedThisCheck = true;
          break;
        case 'BREAKOUT_EXIT':
          await this.haltAndLiquidate(
            price,
            `Price ${price} broke below the grid range (${this.activeGrid.lowerBound}); sold to limit losses`,
            'BREAKOUT_EXIT',
          );
          liquidatedThisCheck = true;
          break;
        case 'BREAKOUT_PAUSE':
          await this.pause(price, `Price ${price} broke ${decision.direction.toLowerCase()} the grid range`, []);
          break;
        case 'BREAKOUT_ALERT':
          await this.breakoutAlert(price, decision.direction);
          break;
      }
    }

    if (this.state.status === 'RUNNING') {
      await this.applyControlMode(control.mode, price);
    } else if (this.state.status === 'STOPPED' && !this.state.liquidationComplete && !liquidatedThisCheck) {
      // Unfinished stop-loss sells are retried on later checks, not straight after the attempt.
      await this.retryLiquidation(price);
    }

    const equity = computeEquity(this.state.ledger, price);
    logger.debug('Tick', {
      price,
      status: this.state.status,
      equity: Number(equity.toFixed(2)),
      drawdownPct: Number(computeDrawdownPercent(this.activeGrid.capitalUsdt, equity).toFixed(2)),
    });

    try {
      await this.maybeCheckLedger(price);
    } catch (err) {
      logger.warn('Ledger check failed', { error: errorMessage(err) });
    }

    await this.refreshSuggestion(price);
    await this.maybeHeartbeat();
  }

  /**
   * Alert-only check that the account actually holds what the ledger says the bot holds. It never
   * changes the ledger or trades. It flags drift from fee estimates, missed fills or manual changes.
   */
  private async maybeCheckLedger(price: number): Promise<void> {
    if (Date.now() - this.lastLedgerCheckAt < LEDGER_CHECK_INTERVAL_MS) return;
    this.lastLedgerCheckAt = Date.now();

    const balances = await this.exchange.getBalances();
    const total = (asset: string): number => {
      const b = balances.get(asset);
      return b ? b.free + b.locked : 0;
    };
    const check = checkLedgerAgainstAccount(
      this.state.ledger,
      { base: total(this.filters.baseAsset), quote: total(this.filters.quoteAsset) },
      price,
      this.activeGrid.capitalUsdt,
    );

    if (!check.exceeded) {
      if (this.ledgerMismatches > 0) logger.info('Ledger matches the account again');
      this.ledgerMismatches = 0;
      this.ledgerAlertSent = false;
      return;
    }

    this.ledgerMismatches++;
    logger.warn('Account holds less than the bot ledger says', {
      baseShortfall: check.baseShortfall,
      quoteShortfall: Number(check.quoteShortfall.toFixed(2)),
      shortfallUsdt: Number(check.shortfallUsdt.toFixed(2)),
      toleranceUsdt: check.toleranceUsdt,
      consecutive: this.ledgerMismatches,
    });

    if (this.ledgerMismatches < 2) {
      // An order can fill between the order sync and the balance fetch, which looks like a gap
      // until the next sync books it. Recheck on the next tick before alerting.
      this.lastLedgerCheckAt = 0;
      return;
    }
    if (this.ledgerAlertSent) return;
    this.ledgerAlertSent = true;

    const { baseAsset, quoteAsset } = this.filters;
    const ledger = this.state.ledger;
    await this.notifier.alert(
      'Account balance is below the bot ledger',
      [
        'The bot\'s internal ledger says it holds more than your Binance account actually has.',
        'Nothing was changed and no trades were made because of this check. The bot keeps running,',
        'but its drawdown and stop-loss figures are based on the ledger, so they may be too optimistic.',
        '',
        `Ledger:     ${ledger.base} ${baseAsset} + ${ledger.quote.toFixed(2)} ${quoteAsset}`,
        `Account:    ${total(baseAsset)} ${baseAsset} + ${total(quoteAsset).toFixed(2)} ${quoteAsset} (free + in orders)`,
        `Shortfall:  ~${check.shortfallUsdt.toFixed(2)} ${quoteAsset} (tolerance ${check.toleranceUsdt.toFixed(2)})`,
        `Price:      ${price}`,
        '',
        'Common causes: funds moved or traded manually, an order handled outside the bot, or a',
        'missed fill. Check your Binance order history. If the account is wrong, consider stopping',
        'the bot.',
      ].join('\n'),
      this.config.binance.useTestnet,
      this.symbol,
    );
  }

  // ---------------------------------------------------------------------------------------------
  // Order management
  // ---------------------------------------------------------------------------------------------

  /** Detect fills / external cancellations for every tracked order. */
  private async syncOrders(): Promise<void> {
    const tracked = this.state.slots.filter((s) => s.clientOrderId !== null);
    if (tracked.length === 0) return;

    const open = await this.exchange.getOpenOrders(this.symbol);
    const openIds = new Set(open.map((o) => o.clientOrderId));

    for (const slot of tracked) {
      const id = slot.clientOrderId;
      if (id === null || openIds.has(id)) continue;
      const snap = await this.exchange.getOrder(this.symbol, id);
      await this.handleFinishedOrder(slot, snap);
    }
  }

  /** Apply the final state of an order that is no longer open on the exchange. */
  private async handleFinishedOrder(slot: OrderState, snap: OrderSnapshot | null): Promise<void> {
    if (snap === null) {
      // Id was reserved but the order never reached the exchange (e.g. crash between save and send).
      logger.warn(`Slot ${slot.index}: order ${slot.clientOrderId} not found on exchange; will re-place`);
      this.clearOrder(slot);
      return;
    }
    if (!TERMINAL_ORDER_STATUSES.has(snap.status)) return;

    if (snap.status === 'FILLED') {
      const fees = await this.feesFor(snap);
      const baseMoved = this.applyExecution(slot.side, snap.executedQty, snap.cummulativeQuoteQty, fees);
      this.state.ledger.realizedTrades++;
      // A buy hands its coins to the slot's sell; null = fee unknown, so the sell uses the estimate.
      slot.heldQuantity = slot.side === 'BUY' ? baseMoved : null;
      const next: Side = slot.side === 'BUY' ? 'SELL' : 'BUY';
      logger.info(`Slot ${slot.index}: ${slot.side} filled`, {
        qty: snap.executedQty,
        price: slot.side === 'BUY' ? slot.buyPrice : slot.sellPrice,
        fees: fees ?? 'estimated',
        next: `${next} @ ${next === 'BUY' ? slot.buyPrice : slot.sellPrice}`,
      });
      slot.side = next;
    } else {
      if (snap.executedQty > 0) {
        this.applyExecution(slot.side, snap.executedQty, snap.cummulativeQuoteQty, await this.feesFor(snap));
      }
      // While pausing/stopping, the bot cancelled the order itself and won't re-place it.
      const next =
        this.state.status !== 'RUNNING'
          ? ` (bot is ${this.state.status})`
          : this.controlMode !== 'RUN'
            ? ` (control mode ${this.controlMode})`
            : '; will re-place';
      logger.warn(`Slot ${slot.index}: order ${snap.clientOrderId} ended as ${snap.status}${next}`, {
        executedQty: snap.executedQty,
      });
    }
    this.clearOrder(slot);
  }

  // ---------------------------------------------------------------------------------------------
  // Daily control sheet
  // ---------------------------------------------------------------------------------------------

  /**
   * Make the working orders match the day's mode (only called while RUNNING):
   *   RUN   normal grid
   *   HOLD  no buys: cancel working buy orders, keep/place sells so profits can still be taken
   *   PAUSE no orders at all; coins are kept
   * (EXIT is handled earlier in the check: it sells everything and stops.)
   */
  private async applyControlMode(mode: ControlMode, price: number): Promise<void> {
    if (mode === 'EXIT') return;
    if (!this.state.gridPlaced) {
      if (mode === 'RUN') await this.initializeGrid(price);
      return;
    }
    if (mode === 'RUN') {
      await this.ensureOrders();
    } else if (mode === 'HOLD') {
      await this.cancelSlotOrders((s) => s.side === 'BUY');
      await this.ensureOrders(true);
    } else if (this.state.slots.some((s) => s.clientOrderId !== null)) {
      await this.cancelAllGridOrders();
    }
  }

  /** Log every control change; email it too (except at startup, where the Started email covers it). */
  private async noteControl(c: ControlDecision, notify: boolean): Promise<void> {
    const key = `${c.mode}|${c.source}|${c.date}|${c.note ?? ''}`;
    if (key === this.controlKey) return;
    const previous = this.controlMode;
    this.controlKey = key;
    this.controlMode = c.mode;
    this.lastControl = c;
    if (c.source === 'disabled') return;

    const where = c.source === 'sheet' ? `row ${c.row ?? '?'}` : 'safe default';
    logger.info(`Control mode ${previous} -> ${c.mode} (${where})`, { date: c.date, reason: c.reason, note: c.note });
    if (!notify) return;
    const lines = [
      `The bot's daily control mode is now ${c.mode} (was ${previous}).`,
      '',
      `Date:    ${c.date}`,
      `Source:  ${c.source === 'sheet' ? `your control sheet, row ${c.row ?? '?'}` : 'safe default (no valid entry for today)'}`,
      `Reason:  ${c.reason || '-'}`,
      ...(c.note ? [`Note:    ${c.note}`] : []),
      '',
      'RUN = normal grid. HOLD = no new buys, sells continue. PAUSE = no orders, coins kept.',
      'EXIT = sell everything and stop. The stop-loss and breakout rules apply in every mode.',
    ].join('\n');
    if (c.source === 'default') {
      await this.notifier.alert(`Control sheet: no valid entry, using ${c.mode}`, lines, this.config.binance.useTestnet, this.symbol);
    } else {
      await this.notifier.notice(`Control mode ${c.mode}`, lines, this.config.binance.useTestnet, this.symbol);
    }
  }

  private manualExitReason(c: ControlDecision): string {
    return `EXIT from control sheet (${c.date}${c.row ? `, row ${c.row}` : ''})${c.reason ? `: ${c.reason}` : ''}`;
  }

  // ---------------------------------------------------------------------------------------------
  // Grid settings from the control sheet (columns D-H)
  // ---------------------------------------------------------------------------------------------

  /**
   * A grid change typed in today's row is validated and recorded as pending. Blank columns mean
   * "keep the current value", so you only type numbers on the day you want a change.
   */
  private async handleSheetSettings(c: ControlDecision): Promise<void> {
    if (c.source !== 'sheet') return;
    if (c.settingsError) return this.reportSettingsIssue(c.settingsError);
    const s = c.settings;
    if (!s) return;

    const current: GridChange = { grid: this.activeGrid, stopLossPercent: this.activeRisk.stopLossPercent };
    const requested: GridChange = {
      grid: {
        ...current.grid,
        ...(s.lowerBound !== undefined ? { lowerBound: s.lowerBound } : {}),
        ...(s.upperBound !== undefined ? { upperBound: s.upperBound } : {}),
        ...(s.levels !== undefined ? { levels: s.levels } : {}),
        ...(s.capitalUsdt !== undefined ? { capitalUsdt: s.capitalUsdt } : {}),
      },
      stopLossPercent: s.stopLossPercent ?? current.stopLossPercent,
    };

    if (sameChange(requested, current)) {
      this.lastSettingsIssue = null;
      if (this.state.pendingGrid) {
        logger.info('Pending grid change cancelled: the sheet matches the current grid again');
        delete this.state.pendingGrid;
        this.pendingBlocker = null;
        this.save();
      }
      return;
    }
    if (this.state.pendingGrid && sameChange(this.state.pendingGrid, requested)) return;

    const problem = this.validateChange(requested);
    if (problem) return this.reportSettingsIssue(`Row ${c.row ?? '?'}: ${problem}`);
    this.lastSettingsIssue = null;

    this.state.pendingGrid = { ...requested, requestedAt: new Date().toISOString(), ...(c.row ? { row: c.row } : {}) };
    this.pendingBlocker = null;
    this.save();
    logger.info('Grid change requested from control sheet', { requested: describeGrid(requested.grid, requested.stopLossPercent) });
    await this.notifier.notice(
      'Grid change requested',
      [
        `Your control sheet (row ${c.row ?? '?'}) asks for a new grid:`,
        '',
        `New:      ${describeGrid(requested.grid, requested.stopLossPercent)}`,
        `Current:  ${describeGrid(current.grid, current.stopLossPercent)}`,
        '',
        'It starts as a fresh session as soon as the bot holds no coins, the price is inside the new',
        'range and enough USDT is free. If the bot is holding coins and you want it now, set the',
        "day's Mode to EXIT (sells everything), then add a row with RUN and these values.",
      ].join('\n'),
      this.config.binance.useTestnet,
      this.symbol,
    );
  }

  /** Static checks on a requested grid; returns why it can't be used, or null. */
  private validateChange(req: GridChange): string | null {
    const g = req.grid;
    if (!(g.upperBound > g.lowerBound)) return `Upper (${g.upperBound}) must be above Lower (${g.lowerBound})`;
    if (!Number.isInteger(g.levels) || g.levels < 2 || g.levels > 20) return `Levels must be a whole number from 2 to 20 (got ${g.levels})`;
    if (g.capitalUsdt > this.config.grid.capitalUsdt) {
      return `Capital ${g.capitalUsdt} is above your .env ceiling (CAPITAL_ALLOCATION_USDT=${this.config.grid.capitalUsdt})`;
    }
    if (req.stopLossPercent > this.config.risk.stopLossPercent || req.stopLossPercent < 1) {
      return `Stop-loss ${req.stopLossPercent}% must be between 1 and your .env STOP_LOSS_PERCENT (${this.config.risk.stopLossPercent}): the sheet can only tighten it`;
    }
    try {
      const plan = computeGridPlan(g, this.filters);
      if (!isSpacingProfitable(plan)) {
        return `spacing ${gridSpacingPercent(plan).toFixed(2)}% between levels doesn't cover fees; use fewer levels or a wider range`;
      }
    } catch (err) {
      return errorMessage(err);
    }
    return null;
  }

  /** Email a sheet problem once (not every check), with the current grid and today's suggestion. */
  private async reportSettingsIssue(message: string): Promise<void> {
    if (message === this.lastSettingsIssue) return;
    this.lastSettingsIssue = message;
    logger.warn(`Control sheet grid settings ignored: ${message}`);
    const sg = this.suggestion;
    await this.notifier.alert(
      'Control sheet: grid settings ignored',
      [
        `The grid values in today's row were not used: ${message}`,
        '',
        `The bot keeps its current grid: ${describeGrid(this.activeGrid, this.activeRisk.stopLossPercent)}.`,
        "Today's mode (RUN/HOLD/PAUSE/EXIT) still applies.",
        ...(sg ? ['', `Suggested range: Lower ${sg.lowerBound}, Upper ${sg.upperBound}, Levels ${sg.levels ?? '-'}`] : []),
      ].join('\n'),
      this.config.binance.useTestnet,
      this.symbol,
    );
  }

  /**
   * Start the pending grid as a fresh session once it's safe. Returns true if a new session started.
   * It never sells coins to make room: that's what EXIT is for.
   */
  private async maybeApplyPending(c: ControlDecision, price: number): Promise<boolean> {
    const p = this.state.pendingGrid;
    if (!p) {
      this.pendingBlocker = null;
      return false;
    }
    let blocker: string | null = null;
    if (c.mode === 'EXIT') blocker = "waiting: today's mode is EXIT";
    else if (this.state.status === 'STOPPED' && !this.state.liquidationComplete) blocker = 'waiting: the last sell-off is still being retried';
    else if (this.state.ledger.base * price >= this.filters.minNotional) {
      blocker = `waiting until the bot holds no ${this.filters.baseAsset} (set Mode to EXIT to sell now)`;
    } else if (price < p.grid.lowerBound || price > p.grid.upperBound) {
      blocker = `waiting: price ${price} is outside the new range`;
    } else {
      const balances = await this.exchange.getBalances();
      const q = balances.get(this.filters.quoteAsset);
      const usdt = (q?.free ?? 0) + (q?.locked ?? 0); // locked: this session's buy orders, cancelled on switch
      if (usdt < p.grid.capitalUsdt) blocker = `waiting: only ${usdt.toFixed(2)} ${this.filters.quoteAsset} available, the new grid needs ${p.grid.capitalUsdt}`;
    }
    if (blocker) {
      if (blocker !== this.pendingBlocker) logger.info(`Pending grid change ${blocker}`);
      this.pendingBlocker = blocker;
      return false;
    }
    await this.startSessionFromSheet(p, price);
    return true;
  }

  private async startSessionFromSheet(p: GridChange, price: number): Promise<void> {
    const old = this.state;
    const oldEquity = computeEquity(old.ledger, price);
    logger.warn(`Starting a new session from your control sheet: ${describeGrid(p.grid, p.stopLossPercent)}`);
    if (old.slots.some((s) => s.clientOrderId !== null)) await this.cancelAllGridOrders();
    const archived = this.store.archive(old);

    const fresh = createInitialState(old.configFingerprint, this.symbol, p.grid.capitalUsdt);
    fresh.grid = { ...p.grid };
    fresh.stopLossPercent = p.stopLossPercent;
    fresh.running = true;
    fresh.lastHeartbeatAt = old.lastHeartbeatAt;
    this.state = fresh;
    this.save();
    this.riskStreak = null;
    this.pendingBlocker = null;
    this.ledgerMismatches = 0;
    this.ledgerAlertSent = false;

    await this.notifier.notice(
      'New grid started from your control sheet',
      [
        `New session ${fresh.sessionId}: ${describeGrid(p.grid, p.stopLossPercent)}.`,
        `Price now: ${price}. Orders are placed on the next check when today's mode is RUN.`,
        '',
        `Previous session ${old.sessionId} (${old.status}) ended with equity ~${oldEquity.toFixed(2)} ${this.filters.quoteAsset}`,
        `against ${old.grid?.capitalUsdt ?? this.config.grid.capitalUsdt} allocated. Its record is kept in ${archived}.`,
      ].join('\n'),
      this.config.binance.useTestnet,
      this.symbol,
    );
  }

  /** Today's range suggestion: at most one computation per day (retried hourly if it fails). */
  private async refreshSuggestion(price: number): Promise<void> {
    const now = Date.now();
    const day = new Date(now).toISOString().slice(0, 10);
    if (this.suggestionDay === day || now - this.suggestionTriedAt < 3_600_000) return;
    this.suggestionTriedAt = now;
    try {
      // Drop today's still-forming candle from the volatility measure.
      const atr = atrFraction((await this.exchange.getDailyCandles(this.symbol, 31)).slice(0, -1), 14);
      const capital = this.state.pendingGrid?.grid.capitalUsdt ?? this.activeGrid.capitalUsdt;
      const s = suggestRange(price, { symbol: this.symbol, capitalUsdt: capital }, this.filters);
      this.suggestion = {
        lowerBound: s.lowerBound,
        upperBound: s.upperBound,
        levels: s.levels,
        atrPercent: atr === null ? null : Number((atr * 100).toFixed(2)),
        basedOnPrice: price,
      };
      this.suggestionDay = day;
    } catch (err) {
      logger.warn('Could not compute today\'s range suggestion', { error: errorMessage(err) });
    }
  }

  /**
   * Place an order for every slot that doesn't have one. Only ever called while RUNNING.
   * With `sellsOnly` (HOLD mode), buy slots are left without an order.
   */
  private async ensureOrders(sellsOnly = false): Promise<void> {
    const pending = this.state.slots.filter((s) => s.clientOrderId === null && (!sellsOnly || s.side === 'SELL'));
    if (pending.length === 0) return;

    let freeBase: number | null = null;
    if (pending.some((s) => s.side === 'SELL')) {
      const balances = await this.exchange.getBalances();
      freeBase = balances.get(this.filters.baseAsset)?.free ?? 0;
    }

    for (const slot of pending) {
      if (this.state.status !== 'RUNNING' || this.stopRequested) return;

      const price = slot.side === 'BUY' ? slot.buyPrice : slot.sellPrice;
      let quantity = slot.quantity;
      if (slot.side === 'SELL') {
        // Sell what the slot actually received when known (all of it if the fee was paid in BNB),
        // otherwise assume the estimated fee was taken. Never more than the slot bought or than
        // is free in the account, so the bot can't sell coins that aren't its own.
        const held = slot.heldQuantity ?? slot.quantity * (1 - ESTIMATED_FEE_RATE);
        quantity = roundToStep(Math.min(held, slot.quantity, freeBase ?? Infinity), this.filters.stepSize, 'down');
      }
      if (quantity < this.filters.minQty || quantity * price < this.filters.minNotional) {
        logger.warn(`Slot ${slot.index}: ${slot.side} quantity ${quantity} too small to place; skipping for now`);
        continue;
      }

      slot.clientOrderId = this.newClientOrderId(`s${slot.index}`);
      this.save(); // persist the id BEFORE sending so a crash can't orphan the order
      try {
        const res = await this.exchange.placeLimitOrder({
          filters: this.filters,
          side: slot.side,
          quantity,
          price,
          clientOrderId: slot.clientOrderId,
        });
        slot.orderId = res.orderId;
        if (slot.side === 'SELL' && freeBase !== null) freeBase -= quantity;
        logger.info(`Slot ${slot.index}: placed ${slot.side} ${quantity} @ ${price}`);
      } catch (err) {
        // A definite rejection means no order exists. If the outcome is unknown (timeout, or a
        // Binance "execution status unknown" code), keep the id and let the next sync find out.
        if (!isUnknownOutcome(err)) this.clearOrder(slot);
        logger.error(`Slot ${slot.index}: failed to place ${slot.side} @ ${price}`, { error: errorMessage(err) });
      }
      this.save();
      await sleep(100); // stay well under order rate limits
    }
  }

  /** Cancel the working orders of the slots matching `which`; fills found on the way are booked. */
  private async cancelSlotOrders(which: (slot: OrderState) => boolean): Promise<{ cancelled: number; failures: number }> {
    let cancelled = 0;
    let failures = 0;
    for (const slot of this.state.slots) {
      const id = slot.clientOrderId;
      if (id === null || !which(slot)) continue;
      try {
        let snap = await this.exchange.cancelOrder(this.symbol, id);
        // Already gone? Find out whether it filled first.
        if (snap === null) snap = await this.exchange.getOrder(this.symbol, id);
        if (snap && snap.status === 'CANCELED') cancelled++;
        await this.handleFinishedOrder(slot, snap);
      } catch (err) {
        failures++;
        logger.error(`Failed to cancel order ${id}`, { error: errorMessage(err) });
      }
    }
    if (cancelled + failures > 0) this.save();
    return { cancelled, failures };
  }

  /**
   * Cancel every order this session has working. Fills discovered while cancelling are booked
   * into the ledger. Returns human-readable notes about what happened.
   */
  private async cancelAllGridOrders(): Promise<string[]> {
    const notes: string[] = [];
    let { cancelled, failures } = await this.cancelSlotOrders(() => true);

    // Sweep for any order from this session that isn't tracked (e.g. crash between send and save).
    try {
      const prefix = `gb-${this.state.sessionId}-`;
      const strays = (await this.exchange.getOpenOrders(this.symbol)).filter((o) => o.clientOrderId.startsWith(prefix));
      for (const o of strays) {
        const snap = await this.exchange.cancelOrder(this.symbol, o.clientOrderId);
        if (snap && snap.executedQty > 0) {
          this.applyExecution(snap.side, snap.executedQty, snap.cummulativeQuoteQty, await this.feesFor(snap));
        }
        cancelled++;
      }
    } catch (err) {
      failures++;
      logger.error('Failed to sweep open orders', { error: errorMessage(err) });
    }

    this.save();
    if (cancelled > 0) notes.push(`Cancelled ${cancelled} open grid order(s)`);
    if (failures > 0) notes.push(`WARNING: ${failures} order cancellation(s) failed - check open orders on Binance`);
    if (cancelled === 0 && failures === 0) notes.push('No open grid orders needed cancelling');
    return notes;
  }

  // ---------------------------------------------------------------------------------------------
  // Safety actions
  // ---------------------------------------------------------------------------------------------

  /** Rule 1: price left the range -> cancel grid orders, PAUSE, notify. */
  private async pause(price: number, reason: string, extraActions: string[]): Promise<void> {
    logger.warn(`PAUSING: ${reason}`);
    this.setStatus('PAUSED', reason);
    const actions = [...extraActions, ...(await this.cancelAllGridOrders())];
    actions.push('Set the bot to PAUSED; it will not place new orders or resume on its own');
    await this.notifier.incident(this.incidentContext('BREAKOUT_PAUSE', price, actions));
  }

  /** BREAKOUT_PAUSE=false: alert once per excursion, keep the grid as is. */
  private async breakoutAlert(price: number, direction: 'ABOVE' | 'BELOW'): Promise<void> {
    logger.warn(`Price ${price} is ${direction.toLowerCase()} the grid range (BREAKOUT_PAUSE=false, alert only)`);
    this.state.breakoutAlertActive = true;
    this.save();
    await this.notifier.incident(
      this.incidentContext('BREAKOUT_ALERT', price, [
        'Left existing grid orders in place because BREAKOUT_PAUSE is set to false',
        'The stop-loss rule remains active',
      ]),
    );
  }

  /**
   * Only act on a rule once it has triggered on `confirmChecks` consecutive checks, so a single
   * spiky price print can't pause the grid or force a sale. A different decision restarts the count.
   */
  private confirmed(decision: Exclude<RiskDecision, { action: 'NONE' }>, price: number): boolean {
    const key = 'direction' in decision ? `${decision.action}:${decision.direction}` : decision.action;
    const count = this.riskStreak?.key === key ? this.riskStreak.count + 1 : 1;
    const needed = this.activeRisk.confirmChecks;
    if (count < needed) {
      this.riskStreak = { key, count };
      logger.warn(`Risk rule ${key} triggered at price ${price}; waiting for confirmation (${count}/${needed})`);
      return false;
    }
    this.riskStreak = null;
    return true;
  }

  /**
   * Rule 2 (stop-loss) and the optional downward-breakout exit: STOP, cancel everything,
   * market-sell, notify. The halt is persisted before any exchange action.
   */
  private async haltAndLiquidate(
    price: number,
    reason: string,
    kind: HaltKind,
    drawdownPercent?: number,
  ): Promise<void> {
    logger.error(`${HALT_LABELS[kind].toUpperCase()}: ${reason}`);
    // Persist the halt first; everything after this is best-effort and retried if it fails.
    this.setStatus('STOPPED', reason);
    this.state.haltKind = kind;
    this.state.liquidationComplete = false;
    this.save();

    const actions = await this.liquidate(price);
    const ctx = this.incidentContext(kind, price, actions);
    if (drawdownPercent !== undefined) ctx.drawdownPercent = drawdownPercent;
    await this.notifier.incident(ctx);
  }

  private async retryLiquidation(price: number): Promise<void> {
    const kind = this.state.haltKind ?? 'STOP_LOSS';
    logger.warn(`Retrying ${HALT_LABELS[kind]} sale`);
    const actions = await this.liquidate(price);
    if (this.state.liquidationComplete) {
      await this.notifier.incident(
        this.incidentContext(kind, price, ['Completed a protective sale that had previously failed', ...actions]),
      );
    }
  }

  /** Cancel all grid orders and market-sell the bot's coins. Never throws. */
  private async liquidate(price: number): Promise<string[]> {
    const actions: string[] = [];
    try {
      actions.push(...(await this.cancelAllGridOrders()));
    } catch (err) {
      actions.push(`WARNING: cancelling orders failed: ${errorMessage(err)}`);
    }

    try {
      // A sell from an earlier attempt may have an unknown outcome; settle it before sending more.
      const earlier = await this.resolvePendingSell();
      if (earlier) actions.push(await this.bookStopLossSell(earlier, 'an earlier attempt'));

      const balances = await this.exchange.getBalances();
      const freeBase = balances.get(this.filters.baseAsset)?.free ?? 0;
      const qty = roundToStep(Math.min(this.state.ledger.base, freeBase), this.filters.stepSize, 'down');

      if (qty < this.filters.minQty || qty * price < this.filters.minNotional) {
        actions.push(
          qty > 0
            ? `Left ${qty} ${this.filters.baseAsset} unsold: below the exchange minimum order size`
            : `No ${this.filters.baseAsset} left for the bot to sell`,
        );
      } else {
        const snap = await this.marketSell(qty);
        actions.push(await this.bookStopLossSell(snap, 'this attempt'));
        if (snap.status !== 'FILLED') {
          // Partly filled market order (thin order book). The remainder is sold on the next check.
          throw new Error(`market sell ended ${snap.status} after selling ${snap.executedQty} of ${qty}`);
        }
      }
      this.state.liquidationComplete = true;
      actions.push('Set the bot to STOPPED; it will not trade again until reconfigured and restarted');
    } catch (err) {
      logger.error('Stop-loss sell did not complete; will retry every check', { error: errorMessage(err) });
      actions.push(
        `WARNING: the market sell did not complete (${errorMessage(err)}). The bot is STOPPED and will keep ` +
          'retrying the sell every check. You may want to check your Binance account directly.',
      );
    }
    this.save();
    return actions;
  }

  /** Book a stop-loss sell into the ledger and describe it for the incident email. */
  private async bookStopLossSell(snap: OrderSnapshot, source: string): Promise<string> {
    this.applyExecution('SELL', snap.executedQty, snap.cummulativeQuoteQty, await this.feesFor(snap));
    const avg = snap.executedQty > 0 ? snap.cummulativeQuoteQty / snap.executedQty : 0;
    return (
      `Sold ${snap.executedQty} ${this.filters.baseAsset} at market (avg ~${avg.toFixed(2)}) for ` +
      `${snap.cummulativeQuoteQty.toFixed(2)} ${this.filters.quoteAsset} (${source})`
    );
  }

  /**
   * Send a stop-loss market sell.
   *
   * Invariant: a new sell is never sent while an earlier one's outcome is unknown. The client id
   * is persisted as pending before sending. A definite rejection clears it and retries with a
   * fresh id. An unknown outcome (timeout etc.) is looked up by that id first; if Binance still
   * can't say what happened, the id stays pending, this throws, and the next check resolves it
   * before doing anything else, even after a restart.
   */
  private async marketSell(quantity: number): Promise<OrderSnapshot> {
    let lastErr: unknown;
    for (let attempt = 1; attempt <= 3; attempt++) {
      const clientOrderId = this.newClientOrderId('sl');
      this.state.pendingSellClientOrderId = clientOrderId;
      this.save();
      try {
        const snap = await this.exchange.placeMarketOrder({ filters: this.filters, side: 'SELL', quantity, clientOrderId });
        this.state.pendingSellClientOrderId = null;
        this.save();
        return snap;
      } catch (err) {
        lastErr = err;
        const unknown = isUnknownOutcome(err);
        logger.error(`Stop-loss market sell attempt ${attempt} failed`, { error: errorMessage(err), unknownOutcome: unknown });
        if (unknown) {
          const executed = await this.resolvePendingSell(); // throws if still unknown
          if (executed) return executed;
          // Confirmed it never executed, so trying again can't double-sell.
        } else {
          this.state.pendingSellClientOrderId = null;
          this.save();
        }
        await sleep(2_000 * attempt);
      }
    }
    throw lastErr;
  }

  /**
   * Settle the pending stop-loss sell, if any. Returns its snapshot when it sold something, or
   * null when there was none or it never executed. Throws, leaving it pending, when Binance can't
   * be reached or the order hasn't finished.
   */
  private async resolvePendingSell(): Promise<OrderSnapshot | null> {
    const id = this.state.pendingSellClientOrderId;
    if (id === null) return null;

    // Right after a timeout an order can briefly be invisible, so "not found" is only trusted
    // after it has been seen repeatedly. A lookup error is never treated as "not found".
    let snap: OrderSnapshot | null = null;
    for (let attempt = 1; attempt <= 3; attempt++) {
      await sleep(2_000 * attempt);
      snap = await this.exchange.getOrder(this.symbol, id);
      if (snap !== null) break;
    }
    if (snap !== null && !TERMINAL_ORDER_STATUSES.has(snap.status)) {
      throw new Error(`earlier stop-loss sell ${id} is still ${snap.status}`);
    }

    logger.info(`Resolved pending stop-loss sell ${id}`, {
      found: snap !== null,
      status: snap?.status,
      executedQty: snap?.executedQty ?? 0,
    });
    this.state.pendingSellClientOrderId = null;
    this.save();
    return snap !== null && snap.executedQty > 0 ? snap : null;
  }

  // ---------------------------------------------------------------------------------------------
  // Helpers
  // ---------------------------------------------------------------------------------------------

  /** Actual fees Binance charged for an executed order; null (use the estimate) if unavailable. */
  private async feesFor(snap: OrderSnapshot): Promise<OrderFees | null> {
    if (snap.fees) return snap.fees;
    if (snap.executedQty <= 0) return { base: 0, quote: 0, other: {} };
    try {
      return await this.exchange.getOrderFees(this.filters, snap.orderId);
    } catch (err) {
      logger.warn(`Could not fetch actual fees for order ${snap.clientOrderId}; using the 0.1% estimate`, {
        error: errorMessage(err),
      });
      return null;
    }
  }

  /**
   * Book an execution into the bot's ledger, using the fees Binance actually charged when known
   * and otherwise assuming ESTIMATED_FEE_RATE was taken from what was received. Fees paid in
   * another asset (e.g. BNB) come from outside the bot's capital and don't change the ledger.
   * Returns the exact base amount received (BUY) or given up (SELL), or null if fees were estimated.
   */
  private applyExecution(side: Side, executedQty: number, quoteQty: number, fees: OrderFees | null): number | null {
    const ledger = this.state.ledger;
    let baseMoved: number;
    if (side === 'BUY') {
      baseMoved = fees ? executedQty - fees.base : executedQty * (1 - ESTIMATED_FEE_RATE);
      ledger.base += baseMoved;
      ledger.quote -= quoteQty + (fees?.quote ?? 0);
    } else {
      baseMoved = executedQty + (fees?.base ?? 0);
      ledger.base = Math.max(0, ledger.base - baseMoved);
      ledger.quote += fees ? quoteQty - fees.quote : quoteQty * (1 - ESTIMATED_FEE_RATE);
    }
    ledger.base = roundToStep(ledger.base, this.filters.stepSize / 1000, 'nearest');
    return fees ? baseMoved : null;
  }

  private clearOrder(slot: OrderState): void {
    slot.clientOrderId = null;
    slot.orderId = null;
  }

  private setStatus(status: BotStatus, reason: string): void {
    this.state.status = status;
    this.state.statusReason = reason;
    this.state.statusChangedAt = new Date().toISOString();
    this.save();
  }

  /** Binance allows [.A-Za-z0-9:/_-]{1,36}; the session prefix lets us find our own orders. */
  private newClientOrderId(tag: string): string {
    this.state.orderCounter++;
    return `gb-${this.state.sessionId}-${tag}-${this.state.orderCounter}`;
  }

  private save(): void {
    this.store.save(this.state);
  }

  private incidentContext(type: IncidentType, price: number, actionsTaken: string[]): IncidentContext {
    const grid = this.activeGrid;
    const risk = this.activeRisk;
    const equity = computeEquity(this.state.ledger, price);
    return {
      type,
      occurredAt: new Date().toISOString(),
      symbol: grid.symbol,
      price,
      lowerBound: grid.lowerBound,
      upperBound: grid.upperBound,
      capitalUsdt: grid.capitalUsdt,
      equityUsdt: Number(equity.toFixed(2)),
      drawdownPercent: Number(computeDrawdownPercent(grid.capitalUsdt, equity).toFixed(2)),
      stopLossPercent: risk.stopLossPercent,
      actionsTaken,
      resultingStatus: this.state.status,
      testnet: this.config.binance.useTestnet,
    };
  }

  snapshot(): StatusSnapshot {
    const grid = this.activeGrid;
    const equity = this.lastPrice === null ? null : computeEquity(this.state.ledger, this.lastPrice);
    const pending = this.state.pendingGrid;
    return {
      status: this.state.status,
      statusReason: this.state.statusReason,
      symbol: grid.symbol,
      price: this.lastPrice,
      lowerBound: grid.lowerBound,
      upperBound: grid.upperBound,
      capitalUsdt: grid.capitalUsdt,
      equityUsdt: equity,
      drawdownPercent: equity === null ? null : computeDrawdownPercent(grid.capitalUsdt, equity),
      ledger: { ...this.state.ledger },
      workingOrders: this.state.slots.filter((s) => s.clientOrderId !== null).length,
      uptimeHours: (Date.now() - this.startedAt) / 3_600_000,
      testnet: this.config.binance.useTestnet,
      ...(this.lastControl && this.lastControl.source !== 'disabled'
        ? {
            control: {
              mode: this.lastControl.mode,
              source: this.lastControl.source,
              date: this.lastControl.date,
              reason: this.lastControl.reason,
              ...(this.lastControl.note ? { note: this.lastControl.note } : {}),
            },
          }
        : {}),
      stopLossPercent: this.activeRisk.stopLossPercent,
      levels: grid.levels,
      ...(pending ? { pendingGrid: `${describeGrid(pending.grid, pending.stopLossPercent)} — ${this.pendingBlocker ?? 'applying'}` } : {}),
      ...(this.suggestion ? { suggestion: this.suggestion } : {}),
    };
  }

  /**
   * Liveness for the HTTP health endpoint: healthy while the check loop keeps completing attempts,
   * even failed ones. A host restart can't fix an exchange or network outage, so failing checks
   * alone must not make the bot look dead; they're reported via consecutiveFailures instead.
   * The margin covers slow ticks (Claude summary timeout, order retries during a halt).
   */
  health(): HealthReport {
    const maxAgeMs = this.config.checkIntervalSeconds * 1000 * 3 + 5 * 60_000;
    const iso = (t: number | null): string | null => (t === null ? null : new Date(t).toISOString());
    return {
      healthy: this.lastTickAttemptAt !== null && Date.now() - this.lastTickAttemptAt < maxAgeMs,
      status: this.loopDone && this.state ? this.state.status : 'STARTING',
      lastAttemptAt: iso(this.lastTickAttemptAt),
      lastSuccessAt: iso(this.lastTickOkAt),
      consecutiveFailures: this.consecutiveFailures,
    };
  }

  private async maybeHeartbeat(): Promise<void> {
    const last = this.state.lastHeartbeatAt ? Date.parse(this.state.lastHeartbeatAt) : 0;
    if (Date.now() - last < this.config.heartbeatIntervalHours * 3_600_000) return;
    // Record the attempt even if sending fails, so a broken SMTP setup doesn't retry every tick.
    this.state.lastHeartbeatAt = new Date().toISOString();
    this.save();
    await this.notifier.status('Heartbeat', this.snapshot());
  }

  // ---------------------------------------------------------------------------------------------
  // Shutdown / crash
  // ---------------------------------------------------------------------------------------------

  /** Graceful stop: finish the current tick, mark a clean shutdown. Open grid orders stay on the exchange. */
  async stop(): Promise<void> {
    this.stopRequested = true;
    this.wake?.();
    if (this.loopDone) await this.loopDone;
    if (this.state) {
      this.state.running = false;
      this.save();
    }
    logger.info('Bot stopped cleanly');
  }

  /** Synchronously record a crash so the next start can report it. Safe to call from crash handlers. */
  recordCrash(err: unknown): void {
    if (!this.state) return;
    try {
      this.state.lastCrash = { at: new Date().toISOString(), message: errorMessage(err) };
      this.save();
    } catch (saveErr) {
      logger.error('Could not persist crash info', { error: errorMessage(saveErr) });
    }
  }
}
