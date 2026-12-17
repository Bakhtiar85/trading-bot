import { describe, expect, it, vi } from 'vitest';
import { cellToDate, ControlManager, decide, localDate, parseSettings, type SheetReader } from './index';

const opts = { defaultMode: 'HOLD' as const, firstRow: 2 };

describe('dates', () => {
  it('uses the control time zone for "today"', () => {
    // 2026-12-17 20:00 UTC is already 2026-12-18 01:00 in Pakistan (UTC+5).
    const t = Date.UTC(2026, 11, 17, 20, 0);
    expect(localDate(t, 'UTC')).toBe('2026-12-17');
    expect(localDate(t, 'Asia/Karachi')).toBe('2026-12-18');
  });

  it('reads Google date serial numbers and text dates', () => {
    expect(cellToDate(46374)).toBe('2026-12-18'); // Sheets serial for 2026-12-18
    expect(cellToDate('2026-12-18')).toBe('2026-12-18');
    expect(cellToDate(' 2026/1/5 ')).toBe('2026-01-05');
    expect(cellToDate('18/12/2026')).toBeNull(); // ambiguous day/month order: rejected
    expect(cellToDate('')).toBeNull();
    expect(cellToDate(null)).toBeNull();
  });
});

describe('decide', () => {
  const today = '2026-12-18';

  it("uses today's row, accepting lower-case modes", () => {
    const rows = [
      ['2026-12-17', 'RUN', 'calm'],
      ['2026-12-18', ' hold ', 'FOMC tomorrow'],
    ];
    expect(decide(rows, today, opts)).toEqual({ mode: 'HOLD', source: 'sheet', date: today, reason: 'FOMC tomorrow', row: 3 });
  });

  it('the last row for today wins, so a correction can be appended', () => {
    const rows = [
      ['2026-12-18', 'RUN', 'morning'],
      ['2026-12-18', 'EXIT', 'bad news'],
    ];
    expect(decide(rows, today, opts)).toMatchObject({ mode: 'EXIT', row: 3 });
  });

  it('falls back to the default when today is missing', () => {
    expect(decide([['2026-12-17', 'RUN', '']], today, opts)).toMatchObject({ mode: 'HOLD', source: 'default', note: 'No row for 2026-12-18' });
    expect(decide([], today, opts)).toMatchObject({ mode: 'HOLD', source: 'default' });
  });

  it('never guesses an unknown mode: default applies, and the note names the row', () => {
    const d = decide([['2026-12-18', 'BUY MORE', '']], today, opts);
    expect(d).toMatchObject({ mode: 'HOLD', source: 'default' });
    expect(d.note).toMatch(/Row 2: mode "BUY MORE"/);
  });
});

describe('grid settings columns (D-H)', () => {
  it('reads numbers and numeric text, and leaves blanks out', () => {
    expect(parseSettings([3300, '4,040', '', 35, '10%'])).toEqual({
      settings: { lowerBound: 3300, upperBound: 4040, capitalUsdt: 35, stopLossPercent: 10 },
    });
    expect(parseSettings([])).toEqual({});
    expect(parseSettings(['', null, undefined])).toEqual({});
  });

  it('rejects anything that is not a positive number, naming the column', () => {
    expect(parseSettings([3300, 'abc']).error).toMatch(/Upper: "abc"/);
    expect(parseSettings([-5]).error).toMatch(/Lower/);
  });

  it("decide() attaches today's settings, and a bad cell never blocks the mode", () => {
    const ok = decide([['2026-12-18', 'RUN', '', 3300, 4040, 6]], '2026-12-18', opts);
    expect(ok).toMatchObject({ mode: 'RUN', settings: { lowerBound: 3300, upperBound: 4040, levels: 6 } });
    const bad = decide([['2026-12-18', 'HOLD', '', 'x']], '2026-12-18', opts);
    expect(bad.mode).toBe('HOLD');
    expect(bad.settingsError).toMatch(/Row 2: Lower/);
  });
});

describe('ControlManager', () => {
  const T0 = Date.UTC(2026, 11, 18, 6, 0);
  const row = (mode: string): unknown[][] => [['2026-12-18', mode, 'r']];
  const make = (reader: SheetReader) => new ControlManager(reader, { pollMs: 5 * 60_000, timeZone: 'UTC', ...opts });

  it('reads the sheet at most once per poll interval', async () => {
    const readRows = vi.fn(async () => row('RUN'));
    const m = make({ readRows });
    await m.get(T0);
    await m.get(T0 + 60_000);
    expect(readRows).toHaveBeenCalledTimes(1);
    await m.get(T0 + 5 * 60_000);
    expect(readRows).toHaveBeenCalledTimes(2);
  });

  it("picks up a same-day edit on the next poll", async () => {
    let mode = 'RUN';
    const m = make({ readRows: async () => row(mode) });
    expect((await m.get(T0)).mode).toBe('RUN');
    mode = 'EXIT';
    expect((await m.get(T0 + 5 * 60_000)).mode).toBe('EXIT');
  });

  it("keeps today's last good read when the sheet is briefly unreachable", async () => {
    let fail = false;
    const m = make({
      readRows: async () => {
        if (fail) throw new Error('network down');
        return row('RUN');
      },
    });
    await m.get(T0);
    fail = true;
    const d = await m.get(T0 + 5 * 60_000);
    expect(d).toMatchObject({ mode: 'RUN', source: 'sheet' });
    expect(d.note).toMatch(/unreachable/);
  });

  it('uses the default when the sheet has never been read today', async () => {
    const m = make({
      readRows: async () => {
        throw new Error('403 not shared');
      },
    });
    expect(await m.get(T0)).toMatchObject({ mode: 'HOLD', source: 'default' });
  });

  it("re-reads at midnight instead of reusing yesterday's decision", async () => {
    const readRows = vi.fn(async () => [['2026-12-18', 'RUN', ''], ['2026-12-19', 'PAUSE', '']]);
    const m = make({ readRows });
    expect((await m.get(Date.UTC(2026, 11, 18, 23, 59))).mode).toBe('RUN');
    expect((await m.get(Date.UTC(2026, 11, 19, 0, 1))).mode).toBe('PAUSE');
    expect(readRows).toHaveBeenCalledTimes(2);
  });

  it('is RUN and never reads anything when no sheet is configured', async () => {
    const m = new ControlManager(null, { pollMs: 0, timeZone: 'UTC', ...opts });
    expect(await m.get(T0)).toMatchObject({ mode: 'RUN', source: 'disabled' });
  });
});
