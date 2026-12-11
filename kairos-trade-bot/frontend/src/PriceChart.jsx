import { useEffect, useMemo, useState } from 'react';
import { api } from './api.js';
import { formatChartPrice, layoutCandles, placeMarkers, timeframeMilliseconds } from './priceChart.js';

const timeframeLabels = {
  '5m': '5 min',
  '15m': '15 min',
  '30m': '30 min',
  '1h': '1 hour',
  '4h': '4 hours',
};

export function PriceChart({ symbols, timeframe, trades }) {
  const savedSymbols = Array.isArray(symbols) ? symbols.filter((item) => typeof item === 'string' && item) : [];
  const symbolsSignature = savedSymbols.join('\u0000');
  const [symbol, setSymbol] = useState(savedSymbols[0] || '');
  const [candles, setCandles] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);

  useEffect(() => {
    if (!savedSymbols.includes(symbol)) setSymbol(savedSymbols[0] || '');
  }, [symbolsSignature]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    let active = true;
    let inFlight = false;
    let requestId = 0;
    let controller;
    setCandles([]);
    setError(false);
    setLoading(Boolean(symbol));

    const refresh = async () => {
      if (!active || !symbol || document.visibilityState === 'hidden' || inFlight) return;
      inFlight = true;
      const currentRequest = ++requestId;
      controller = new AbortController();
      try {
        const query = new URLSearchParams({ symbol, timeframe: timeframe || '15m', limit: '100' });
        const result = await api(`/market/candles?${query}`, { signal: controller.signal });
        if (active && currentRequest === requestId && document.visibilityState !== 'hidden') {
          setCandles(Array.isArray(result?.candles) ? result.candles : []);
          setError(false);
        }
      } catch (requestError) {
        if (active && requestError.name !== 'AbortError') setError(true);
      } finally {
        if (active && currentRequest === requestId) {
          inFlight = false;
          controller = undefined;
          setLoading(false);
        }
      }
    };

    if (symbol) refresh();
    const interval = window.setInterval(refresh, 15_000);
    const onVisibilityChange = () => {
      if (document.visibilityState === 'hidden') controller?.abort();
      else refresh();
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      active = false;
      requestId += 1;
      controller?.abort();
      window.clearInterval(interval);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [symbol, timeframe]);

  const layout = useMemo(() => layoutCandles(candles, { width: 744, height: 250, pad: 12 }), [candles]);
  const markers = useMemo(() => placeMarkers(candles, trades, symbol, timeframeMilliseconds(timeframe)),
    [candles, trades, symbol, timeframe]);
  const candleWidth = Math.max(2, Math.min(12, (720 / Math.max(candles.length, 1)) * 0.62));
  const label = timeframeLabels[timeframe] || timeframe || '15 min';

  return <section className="panel price-chart-panel" aria-labelledby="price-chart-title">
    <div className="panel-heading chart-heading">
      <div>
        <div className="eyebrow">MARKET PRICE</div>
        <h2 id="price-chart-title">{symbol || 'Price chart'}, {label}</h2>
      </div>
      {savedSymbols.length > 1 && <label className="price-chart-market">
        <span className="sr-only">Chart market</span>
        <select value={symbol} onChange={(event) => setSymbol(event.target.value)} aria-label="Chart market">
          {savedSymbols.map((market) => <option key={market} value={market}>{market}</option>)}
        </select>
      </label>}
    </div>

    {loading && !candles.length
      ? <div className="price-chart-skeleton" aria-label="Loading price chart" />
      : candles.length > 0 && <div className="price-chart-host">
        <svg viewBox="0 0 800 280" role="img"
          aria-label={`Candlestick price chart for ${symbol} at ${label}`} preserveAspectRatio="none">
          {layout.gridlines.map((price, index) => {
            const y = 12 + ((250 - 24) * index) / 4;
            return <g key={`grid-${index}`}>
              <line className="price-chart-grid" x1="12" x2="758" y1={y} y2={y}/>
              <text className="price-chart-label" x="792" y={y + 3} textAnchor="end">{formatChartPrice(price)}</text>
            </g>;
          })}
          {layout.candles.map((candle, index) => (
            <g key={`candle-${index}`} className={candle.up ? 'price-candle-up' : 'price-candle-down'}>
              <line x1={candle.x} x2={candle.x} y1={candle.wickY1} y2={candle.wickY2}/>
              <rect x={candle.x - candleWidth / 2} y={candle.bodyY} width={candleWidth}
                height={candle.bodyHeight}/>
            </g>
          ))}
          {markers.map((marker, index) => {
            const candle = layout.candles[marker.index];
            const y = marker.kind === 'buy'
              ? Math.min(267, candle.lowY + 9)
              : Math.max(5, candle.highY - 9);
            const points = marker.kind === 'buy'
              ? `${candle.x},${y - 5} ${candle.x - 5},${y + 4} ${candle.x + 5},${y + 4}`
              : `${candle.x},${y + 5} ${candle.x - 5},${y - 4} ${candle.x + 5},${y - 4}`;
            return <polygon key={`marker-${marker.kind}-${index}`}
              className={`price-chart-marker price-chart-marker-${marker.kind}`}
              points={points}>
              <title>{marker.label}</title>
            </polygon>;
          })}
        </svg>
      </div>}
    {error && <div className="price-chart-message" role="status">Price data is temporarily unavailable. Retrying…</div>}
    {!loading && !error && !candles.length &&
      <div className="price-chart-message" role="status">No price candles are available for this market.</div>}
    <div className="price-chart-note">Triangles mark your bot's real entries and exits.</div>
  </section>;
}
