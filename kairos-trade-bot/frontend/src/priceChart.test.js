import assert from 'node:assert/strict';
import { formatChartPrice, layoutCandles, placeMarkers, timeframeMilliseconds } from './priceChart.js';

const candles = [
  [1_000, 9, 12, 8, 11, 20],
  [901_000, 11, 12, 8, 9, 15],
  [1_801_000, 9, 10, 9, 9, 8],
];

const layout = layoutCandles(candles, { width: 100, height: 100, pad: 10 });
assert.equal(layout.candles.length, 3);
assert.equal(layout.candles[0].x, 10 + (80 / 3) / 2, 'candles are centered in equal-width slots');
assert.equal(layout.candles[0].up, true);
assert.equal(layout.candles[1].up, false);
assert.equal(layout.candles[2].bodyHeight, 2, 'doji bodies remain visible');
assert.equal(layout.priceMin, 8);
assert.equal(layout.priceMax, 12);
assert.deepEqual(layout.gridlines, [12, 11, 10, 9, 8]);

const trades = [
  { symbol: 'BTC/USDT', status: 'closed', opened_at: 60_000, closed_at: 960_000, entry: 9.5, exit: 10.5 },
  { symbol: 'BTC/USDT', status: 'open', opened_at: 1_850_000, entry: 9.25, exit: null },
  { symbol: 'ETH/USDT', status: 'closed', opened_at: 60_000, closed_at: 960_000, entry: 9, exit: 10 },
  { symbol: 'BTC/USDT', status: 'closed', opened_at: 9_000_000, closed_at: 9_600_000, entry: 9, exit: 10 },
];
assert.deepEqual(placeMarkers(candles, trades, 'BTC/USDT', 900_000), [
  { index: 0, kind: 'buy', price: 9.5, label: 'Bought BTC/USDT at 9.50' },
  { index: 1, kind: 'sell', price: 10.5, label: 'Sold BTC/USDT at 10.50' },
  { index: 2, kind: 'buy', price: 9.25, label: 'Bought BTC/USDT at 9.25' },
]);
assert.equal(timeframeMilliseconds('15m'), 900_000);
assert.equal(formatChartPrice(64_120.5), '64,120.50');
process.stdout.write('Candlestick layout and trade-marker checks passed.\n');
