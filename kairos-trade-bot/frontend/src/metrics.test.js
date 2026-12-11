import assert from 'node:assert/strict';
import { cumulativePnlPoints, localDayStart, realizedPnl, winRate } from './metrics.js';

const trades = [
  { status: 'closed', pnl: '12.5', closed_at: '2026-12-04T10:00:00Z' },
  { status: 'closed', pnl: '-4.25', closed_at: '2026-12-04T11:00:00Z' },
  { status: 'open', pnl: null, closed_at: null },
];

assert.equal(realizedPnl(trades), 8.25, 'realized PnL uses closed persisted rows only');

assert.equal(winRate([{ status: 'open', pnl: null }, { status: 'closed', pnl: null }]), null,
  'win rate is unknown when no closed trade has a PnL');

assert.equal(winRate(trades), 50, 'win rate counts only positive closed trades');

const points = cumulativePnlPoints([...trades, { status: 'closed', pnl: 99, closed_at: 'invalid' }]);
assert.equal(points.length, 2, 'invalid dates are omitted from the chart data');
assert.equal(points[0].value, 12.5);
assert.equal(points[1].value, 8.25, 'cumulative PnL follows close time');

const sameSecond = [
  { status: 'closed', pnl: 1, closed_at: '2026-12-04T10:00:00.100Z' },
  { status: 'closed', pnl: 2, closed_at: '2026-12-04T10:00:00.800Z' },
];
const sameSecondPoints = cumulativePnlPoints(sameSecond);
assert.ok(sameSecondPoints[1].time > sameSecondPoints[0].time,
  'same-second exits get ordered chart timestamps');

const date = new Date(2026, 11, 5, 14, 30);
assert.equal(localDayStart(date), new Date(2026, 11, 5).getTime(), 'day start uses local midnight');
process.stdout.write('5 dashboard metric checks passed.\n');
