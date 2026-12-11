const TIMEFRAME_MS = {
  '5m': 5 * 60_000,
  '15m': 15 * 60_000,
  '30m': 30 * 60_000,
  '1h': 60 * 60_000,
  '4h': 4 * 60 * 60_000,
};

const finite = (value) => value !== null && value !== undefined && value !== '' && Number.isFinite(Number(value));

export function timeframeMilliseconds(timeframe) {
  return TIMEFRAME_MS[timeframe] || TIMEFRAME_MS['15m'];
}

export function formatChartPrice(value) {
  return Number(value).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

export function layoutCandles(candles, { width = 800, height = 280, pad = 10 } = {}) {
  const rows = Array.isArray(candles) ? candles : [];
  const values = rows.flatMap((row) => [Number(row[2]), Number(row[3])]).filter(Number.isFinite);
  let priceMin = values.length ? Math.min(...values) : 0;
  let priceMax = values.length ? Math.max(...values) : 1;
  if (priceMin === priceMax) {
    const expansion = Math.max(Math.abs(priceMin) * 0.001, 0.00000001);
    priceMin -= expansion;
    priceMax += expansion;
  }
  const gridlines = Array.from({ length: 5 }, (_, index) =>
    priceMax - ((priceMax - priceMin) * index) / 4);
  const yForPrice = (price) => pad + ((priceMax - price) / (priceMax - priceMin)) * (height - 2 * pad);
  const slot = rows.length ? (width - 2 * pad) / rows.length : 0;
  const candleLayouts = rows.map((row, index) => {
    const open = Number(row[1]);
    const high = Number(row[2]);
    const low = Number(row[3]);
    const close = Number(row[4]);
    const openY = yForPrice(open);
    const closeY = yForPrice(close);
    return {
      x: pad + slot * (index + 0.5),
      wickY1: yForPrice(high),
      wickY2: yForPrice(low),
      highY: yForPrice(high),
      lowY: yForPrice(low),
      bodyY: Math.min(openY, closeY),
      bodyHeight: Math.max(2, Math.abs(openY - closeY)),
      up: close >= open,
    };
  });
  return { candles: candleLayouts, priceMin, priceMax, gridlines };
}

function timestamp(value) {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value !== 'string' || !value) return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

export function placeMarkers(candles, trades, symbol, timeframeMs) {
  if (!Array.isArray(candles) || !Array.isArray(trades) || !Number.isFinite(timeframeMs) || timeframeMs <= 0) {
    return [];
  }
  const markers = [];
  trades.forEach((trade) => {
    if (trade.symbol !== symbol) return;
    const events = [{ time: timestamp(trade.opened_at), kind: 'buy', price: trade.entry }];
    if (trade.status === 'closed') {
      events.push({ time: timestamp(trade.closed_at), kind: 'sell', price: trade.exit });
    }
    events.forEach(({ time, kind, price }) => {
      if (time === null || !finite(price)) return;
      const index = candles.findIndex((candle) => {
        const start = Number(candle[0]);
        return Number.isFinite(start) && start <= time && time < start + timeframeMs;
      });
      if (index < 0) return;
      const numericPrice = Number(price);
      markers.push({
        index,
        kind,
        price: numericPrice,
        label: `${kind === 'buy' ? 'Bought' : 'Sold'} ${symbol} at ${formatChartPrice(numericPrice)}`,
      });
    });
  });
  return markers;
}
