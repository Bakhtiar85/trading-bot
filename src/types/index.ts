/**
 * Shared TypeScript interfaces used across modules.
 * Keep this file free of runtime logic.
 */

export type Side = 'BUY' | 'SELL';

/** Lifecycle state of the bot. PAUSED and STOPPED are terminal until a manual config change + restart. */
export type BotStatus = 'RUNNING' | 'PAUSED' | 'STOPPED';

export interface GridConfig {
  symbol: string;
  lowerBound: number;
  upperBound: number;
  levels: number;
  capitalUsdt: number;
}

export interface RiskConfig {
  stopLossPercent: number;
  breakoutPause: boolean;
  /** When price breaks BELOW the range (and breakoutPause is on): PAUSE keeps the coins, SELL sells them and stops. */
  breakoutBelowAction: 'PAUSE' | 'SELL';
  /** A pause/sell rule must trigger on this many consecutive checks before the bot acts (spike filter). */
  confirmChecks: number;
}

export interface BinanceConfig {
  apiKey: string;
  apiSecret: string;
  useTestnet: boolean;
  httpBase: string;
}

export interface SmtpConfig {
  host: string;
  port: number;
  user: string;
  pass: string;
  to: string;
}

/** Password-protected status/logs page. null when STATUS_PASSWORD is not set (page disabled). */
export interface StatusPageConfig {
  password: string;
  host: string;
  port: number;
}

/** Daily control sheet (see src/control). null when CONTROL_SHEET_ID is not set (feature off). */
export interface ControlSheetConfig {
  spreadsheetId: string;
  range: string;
  /** Row number of the range's first row, used in messages ("Row 37"). */
  firstRow: number;
  serviceAccountFile: string;
  pollMinutes: number;
  timeZone: string;
  defaultMode: 'RUN' | 'HOLD' | 'PAUSE';
}

export interface Config {
  binance: BinanceConfig;
  grid: GridConfig;
  risk: RiskConfig;
  checkIntervalSeconds: number;
  heartbeatIntervalHours: number;
  statusPage: StatusPageConfig | null;
  controlSheet: ControlSheetConfig | null;
  anthropicApiKey: string | null;
  /** null when SMTP is not configured; emails are then only logged. */
  smtp: SmtpConfig | null;
  logLevel: string;
  dataDir: string;
  logDir: string;
}

/** Exchange trading rules for a symbol (from exchangeInfo filters). */
export interface SymbolFilters {
  symbol: string;
  baseAsset: string;
  quoteAsset: string;
  tickSize: number;
  stepSize: number;
  minQty: number;
  minNotional: number;
}

/** A single computed grid slot: buy at `buyPrice`, then sell the same coins at `sellPrice`. */
export interface GridSlotPlan {
  index: number;
  buyPrice: number;
  sellPrice: number;
  /** Base-asset quantity bought at buyPrice (already rounded to stepSize). */
  quantity: number;
}

export interface GridPlan {
  prices: number[];
  slots: GridSlotPlan[];
  quotePerSlot: number;
}

/** Persisted live state of one grid slot. */
export interface OrderState extends GridSlotPlan {
  /** Which order this slot is currently waiting on. */
  side: Side;
  /** Client order id of the working order; set BEFORE the order is sent so a crash can't orphan it. */
  clientOrderId: string | null;
  orderId: number | null;
  /**
   * Base asset this slot actually received when its buy filled (after any fee taken in the base
   * asset). The sell offers exactly this, rounded to the lot step. null/absent = unknown, in which
   * case the sell assumes the estimated fee was deducted. Optional so older state files load.
   */
  heldQuantity?: number | null;
}

/** Bot-internal accounting of funds under management (not the whole account balance). */
export interface Ledger {
  quote: number;
  base: number;
  realizedTrades: number;
}

export interface InitialBuyState {
  clientOrderId: string;
  quantity: number;
  done: boolean;
}

export interface PersistedState {
  version: 1;
  sessionId: string;
  configFingerprint: string;
  symbol: string;
  status: BotStatus;
  statusReason: string | null;
  statusChangedAt: string;
  createdAt: string;
  ledger: Ledger;
  slots: OrderState[];
  initialBuy: InitialBuyState | null;
  gridPlaced: boolean;
  /** Only meaningful when STOPPED: whether the stop-loss sell completed. Retried on restart if false. */
  liquidationComplete: boolean;
  /**
   * Client id of a stop-loss sell whose outcome is not yet known (e.g. the request timed out).
   * No new sell may be sent until this is resolved, so a timeout can never cause a double sell.
   */
  pendingSellClientOrderId: string | null;
  orderCounter: number;
  lastHeartbeatAt: string | null;
  /** Set true while running; cleared on graceful shutdown. true at startup => previous run crashed. */
  running: boolean;
  lastCrash: { at: string; message: string } | null;
  /** Used when BREAKOUT_PAUSE=false so the alert is sent once per excursion, not every tick. */
  breakoutAlertActive: boolean;
  /** Why the bot was STOPPED, so a retried sell is reported correctly. Optional so older state files load. */
  haltKind?: 'STOP_LOSS' | 'BREAKOUT_EXIT' | 'MANUAL_EXIT';
  /**
   * The grid this session trades and its stop-loss. Set from .env when the session starts, or from
   * your control sheet when a sheet change started it. Absent in older state files (= .env values).
   */
  grid?: GridConfig;
  stopLossPercent?: number;
  /** A validated grid change from the control sheet, waiting until it is safe to start a new session. */
  pendingGrid?: { grid: GridConfig; stopLossPercent: number; requestedAt: string; row?: number };
}

export type IncidentType =
  | 'BREAKOUT_PAUSE'
  | 'BREAKOUT_ALERT'
  | 'BREAKOUT_EXIT'
  | 'MANUAL_EXIT'
  | 'STOP_LOSS'
  | 'CRASH_RESTART';

/** Structured facts about an incident. Passed to Claude for a summary and rendered into the email. */
export interface IncidentContext {
  type: IncidentType;
  occurredAt: string;
  symbol: string;
  price: number | null;
  lowerBound: number;
  upperBound: number;
  capitalUsdt: number;
  equityUsdt: number | null;
  drawdownPercent: number | null;
  stopLossPercent: number;
  /** Plain-language list of what the bot ALREADY did. */
  actionsTaken: string[];
  resultingStatus: BotStatus;
  testnet: boolean;
  errorMessage?: string;
}

/** Point-in-time status used for heartbeat and startup emails. */
export interface StatusSnapshot {
  status: BotStatus;
  statusReason: string | null;
  symbol: string;
  price: number | null;
  lowerBound: number;
  upperBound: number;
  capitalUsdt: number;
  equityUsdt: number | null;
  drawdownPercent: number | null;
  ledger: Ledger;
  workingOrders: number;
  uptimeHours: number;
  testnet: boolean;
  /** Today's mode from the daily control sheet; absent when no sheet is configured. */
  control?: { mode: string; source: string; date: string; reason: string; note?: string };
  stopLossPercent?: number;
  levels?: number;
  /** A grid change from the sheet that is waiting to take effect, and why it is waiting. */
  pendingGrid?: string;
  /** Today's range suggestion (arithmetic, not advice); copy it into the sheet to use it. */
  suggestion?: { lowerBound: number; upperBound: number; levels: number | null; atrPercent: number | null; basedOnPrice: number };
}

/** Body of GET /health. Deliberately carries no balances or prices, since the endpoint may be public. */
export interface HealthReport {
  /** The check loop is alive: an attempt (successful or not) finished recently. */
  healthy: boolean;
  status: BotStatus | 'STARTING';
  lastAttemptAt: string | null;
  lastSuccessAt: string | null;
  consecutiveFailures: number;
}

export type RiskDecision =
  | { action: 'NONE' }
  | { action: 'STOP_LOSS'; drawdownPercent: number; equity: number }
  | { action: 'BREAKOUT_PAUSE'; direction: 'ABOVE' | 'BELOW' }
  | { action: 'BREAKOUT_EXIT'; direction: 'BELOW' }
  | { action: 'BREAKOUT_ALERT'; direction: 'ABOVE' | 'BELOW' };
