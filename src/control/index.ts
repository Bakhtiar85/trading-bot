/**
 * Daily control from a Google Sheet that YOU fill in. One row per day:
 *
 *   A: Date (YYYY-MM-DD, in CONTROL_TIMEZONE)   B: Mode (RUN | HOLD | PAUSE | EXIT)   C: Reason
 *   D: Lower   E: Upper   F: Levels   G: Capital (USDT)   H: Stop-loss %     (all optional;
 *      blank = keep the current value; validated by the bot before use)
 *
 * The bot only reads fixed cells and only accepts those four modes; nothing in the sheet is
 * interpreted as free text. It never overrides the hard safety rules (stop-loss, breakout exit),
 * and if today's entry is missing, invalid or unreadable it falls back to a safe default mode.
 *
 * Access is read-only, through a Google service account the sheet is shared with (Viewer).
 */
import { auth, sheets } from '@googleapis/sheets';
import { errorMessage, logger } from '../logger';

export const CONTROL_MODES = ['RUN', 'HOLD', 'PAUSE', 'EXIT'] as const;
export type ControlMode = (typeof CONTROL_MODES)[number];

export interface ControlDecision {
  mode: ControlMode;
  /** sheet = today's row; default = no valid row (fallback mode); disabled = no sheet configured. */
  source: 'sheet' | 'default' | 'disabled';
  /** The day this decision applies to (YYYY-MM-DD in the control time zone). */
  date: string;
  reason: string;
  /** Why the default was used, or that the last good read is being reused. */
  note?: string;
  /** 1-based sheet row the mode came from. */
  row?: number;
  /** Grid settings typed in today's row (columns D-H); only the filled-in ones are present. */
  settings?: SheetSettings;
  /** Why columns D-H were ignored (e.g. "Upper: 'abc' is not a number"); the mode still applies. */
  settingsError?: string;
}

/** Optional grid overrides from columns D-H. Blank cells are simply absent. */
export interface SheetSettings {
  lowerBound?: number;
  upperBound?: number;
  levels?: number;
  capitalUsdt?: number;
  stopLossPercent?: number;
}

const SETTING_COLUMNS: Array<{ key: keyof SheetSettings; label: string }> = [
  { key: 'lowerBound', label: 'Lower' },
  { key: 'upperBound', label: 'Upper' },
  { key: 'levels', label: 'Levels' },
  { key: 'capitalUsdt', label: 'Capital' },
  { key: 'stopLossPercent', label: 'Stop-loss %' },
];

/** Parse columns D-H. Numbers or numeric text ("3,300", "10%") are accepted; anything else is an error. */
export function parseSettings(cells: unknown[]): { settings?: SheetSettings; error?: string } {
  const settings: SheetSettings = {};
  for (const [i, col] of SETTING_COLUMNS.entries()) {
    const cell = cells[i];
    if (cell === undefined || cell === null || (typeof cell === 'string' && cell.trim() === '')) continue;
    const value = typeof cell === 'number' ? cell : Number(String(cell).replace(/[,%\s]/g, ''));
    if (!Number.isFinite(value) || value <= 0) return { error: `${col.label}: "${String(cell)}" is not a positive number` };
    settings[col.key] = value;
  }
  return Object.keys(settings).length > 0 ? { settings } : {};
}

export interface ControlOptions {
  pollMs: number;
  timeZone: string;
  /** Used when today's row is missing or invalid. EXIT is never allowed as a default. */
  defaultMode: Exclude<ControlMode, 'EXIT'>;
  /** Sheet row number of the first data row (row 2 when row 1 holds headers). */
  firstRow: number;
}

/** Calendar date (YYYY-MM-DD) of `epochMs` in `timeZone`. */
export function localDate(epochMs: number, timeZone: string): string {
  // en-CA formats dates as YYYY-MM-DD.
  return new Intl.DateTimeFormat('en-CA', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(epochMs);
}

/**
 * Normalise a date cell. Google returns real dates as serial numbers (days since 1899-12-30)
 * when asked for unformatted values; text dates are accepted as YYYY-MM-DD or YYYY/MM/DD.
 */
export function cellToDate(cell: unknown): string | null {
  if (typeof cell === 'number' && Number.isFinite(cell) && cell > 0) {
    return new Date(Date.UTC(1899, 11, 30) + Math.floor(cell) * 86_400_000).toISOString().slice(0, 10);
  }
  if (typeof cell === 'string') {
    const m = /^\s*(\d{4})[-/](\d{1,2})[-/](\d{1,2})\s*$/.exec(cell);
    if (m) return `${m[1]}-${(m[2] ?? '').padStart(2, '0')}-${(m[3] ?? '').padStart(2, '0')}`;
  }
  return null;
}

/**
 * Pick today's decision from the sheet rows. If several rows carry today's date, the LAST one
 * wins (so you can append a correction). A row for today with an unknown mode is an error, not
 * something to guess at: the default mode applies and the note says why.
 */
export function decide(rows: unknown[][], today: string, opts: Pick<ControlOptions, 'defaultMode' | 'firstRow'>): ControlDecision {
  let found: { mode: unknown; reason: unknown; row: number; rest: unknown[] } | null = null;
  rows.forEach((r, i) => {
    if (cellToDate(r[0]) === today) found = { mode: r[1], reason: r[2], row: opts.firstRow + i, rest: r.slice(3, 8) };
  });
  const fallback = (note: string): ControlDecision => ({ mode: opts.defaultMode, source: 'default', date: today, reason: '', note });

  if (found === null) return fallback(`No row for ${today}`);
  const { mode, reason, row, rest } = found as { mode: unknown; reason: unknown; row: number; rest: unknown[] };
  const normalized = typeof mode === 'string' ? mode.trim().toUpperCase() : '';
  if (!(CONTROL_MODES as readonly string[]).includes(normalized)) {
    return fallback(`Row ${row}: mode "${String(mode ?? '')}" is not one of ${CONTROL_MODES.join(', ')}`);
  }
  const parsed = parseSettings(rest);
  return {
    mode: normalized as ControlMode,
    source: 'sheet',
    date: today,
    reason: typeof reason === 'string' || typeof reason === 'number' ? String(reason).trim().slice(0, 300) : '',
    row,
    ...(parsed.settings ? { settings: parsed.settings } : {}),
    ...(parsed.error ? { settingsError: `Row ${row}: ${parsed.error}` } : {}),
  };
}

export interface SheetReader {
  readRows(): Promise<unknown[][]>;
}

/** Reads Date/Mode/Reason for all rows in ONE request (a year of rows is only a few KB). */
export class GoogleSheetReader implements SheetReader {
  private readonly client;

  constructor(
    private readonly spreadsheetId: string,
    private readonly range: string,
    keyFile: string,
  ) {
    const googleAuth = new auth.GoogleAuth({ keyFile, scopes: ['https://www.googleapis.com/auth/spreadsheets.readonly'] });
    this.client = sheets({ version: 'v4', auth: googleAuth });
  }

  async readRows(): Promise<unknown[][]> {
    const res = await this.client.spreadsheets.values.get(
      {
        spreadsheetId: this.spreadsheetId,
        range: this.range,
        valueRenderOption: 'UNFORMATTED_VALUE',
        dateTimeRenderOption: 'SERIAL_NUMBER',
      },
      { timeout: 15_000 },
    );
    const values: unknown = res.data.values;
    return Array.isArray(values) ? values.filter((r): r is unknown[] => Array.isArray(r)) : [];
  }
}

/**
 * Caches the decision and re-reads the sheet at most every `pollMs`. If a read fails, today's
 * last good decision is kept (a network blip shouldn't flip RUN -> HOLD -> RUN); with no good read
 * today, the default mode applies.
 */
export class ControlManager {
  private cached: ControlDecision | null = null;
  private lastGood: ControlDecision | null = null;
  private lastReadAt = Number.NEGATIVE_INFINITY;

  constructor(
    private readonly reader: SheetReader | null,
    private readonly opts: ControlOptions,
  ) {}

  get enabled(): boolean {
    return this.reader !== null;
  }

  async get(now = Date.now()): Promise<ControlDecision> {
    const today = localDate(now, this.opts.timeZone);
    if (!this.reader) return { mode: 'RUN', source: 'disabled', date: today, reason: '' };
    if (this.cached && this.cached.date === today && now - this.lastReadAt < this.opts.pollMs) return this.cached;

    this.lastReadAt = now;
    try {
      const decision = decide(await this.reader.readRows(), today, this.opts);
      if (decision.source === 'sheet') this.lastGood = decision;
      this.cached = decision;
    } catch (err) {
      logger.warn('Control sheet could not be read', { error: errorMessage(err) });
      this.cached =
        this.lastGood && this.lastGood.date === today
          ? { ...this.lastGood, note: `Sheet unreachable (${errorMessage(err)}); using the last read` }
          : { mode: this.opts.defaultMode, source: 'default', date: today, reason: '', note: `Sheet unreachable: ${errorMessage(err)}` };
    }
    return this.cached;
  }
}
