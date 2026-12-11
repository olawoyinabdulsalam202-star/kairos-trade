export function realizedPnl(trades, predicate = () => true) {
  return trades
    .filter((trade) => trade.status === 'closed' && trade.pnl != null && predicate(trade))
    .reduce((sum, trade) => sum + (Number.isFinite(Number(trade.pnl)) ? Number(trade.pnl) : 0), 0);
}

export function winRate(trades) {
  const closed = trades.filter((trade) => trade.status === 'closed' && trade.pnl != null && Number.isFinite(Number(trade.pnl)));
  if (!closed.length) return null;
  return (closed.filter((trade) => Number(trade.pnl) > 0).length / closed.length) * 100;
}

export function cumulativePnlPoints(trades) {
  const closed = trades
    .filter((trade) => trade.status === 'closed' && trade.closed_at && trade.pnl != null && Number.isFinite(Number(trade.pnl)))
    .filter((trade) => Number.isFinite(Date.parse(trade.closed_at)))
    .sort((a, b) => Date.parse(a.closed_at) - Date.parse(b.closed_at));
  let running = 0;
  let lastTime = 0;
  return closed.map((trade) => {
    running += Number(trade.pnl);
    const rawTime = Math.floor(Date.parse(trade.closed_at) / 1000);
    const time = Math.max(lastTime + 1, rawTime);
    lastTime = time;
    return { time, value: running, trade };
  }).filter((point) => Number.isFinite(point.time));
}

export function localDayStart(now = new Date()) {
  return new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
}
