import { tradeExitFills } from './chart-series.js';

export function indexTradeEventsByDate(trades) {
  const eventsByDate = Object.create(null);
  const add = (date, event) => ((eventsByDate[date] ||= []).push(event));
  for (const t of trades) {
    add(t.entry.date, {
      kind: 'ENTRY',
      side: 'entry',
      t,
      leg: t.entry,
      fill: t.entry,
      quantity: t.quantity,
    });
    for (const fill of tradeExitFills(t)) {
      const kind = fill.executed === false ? 'TERMINAL' : fill.kind === 'partial' ? 'PARTIAL_EXIT' : 'EXIT';
      add(fill.date, { kind, side: 'exit', t, leg: fill, fill, quantity: fill.quantity ?? t.quantity });
    }
  }
  return eventsByDate;
}
