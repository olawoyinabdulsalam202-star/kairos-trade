import { useEffect, useMemo, useRef } from 'react';
import { createChart, createSeriesMarkers, LineSeries } from 'lightweight-charts';
import { cumulativePnlPoints } from './metrics.js';

const ranges = {
  '7D': 7 * 24 * 60 * 60,
  '30D': 30 * 24 * 60 * 60,
  Loaded: Infinity,
};

export function PnlChart({ trades, range, onRangeChange, currency }) {
  const hostRef = useRef(null);
  const points = useMemo(() => cumulativePnlPoints(trades), [trades]);
  const cutoff = Math.floor(Date.now() / 1000) - ranges[range];
  const visible = useMemo(() => points.filter((point) => point.time >= cutoff), [points, cutoff]);

  useEffect(() => {
    const host = hostRef.current;
    if (!host || visible.length < 2) return undefined;

    const chart = createChart(host, {
      autoSize: true,
      height: 230,
      layout: {
        background: { color: '#161a1e' },
        textColor: '#848e9c',
        fontFamily: 'IBM Plex Mono, monospace',
        fontSize: 11,
        attributionLogo: true,
      },
      grid: {
        vertLines: { color: '#20252b' },
        horzLines: { color: '#20252b' },
      },
      rightPriceScale: { borderColor: '#2b3139' },
      timeScale: { borderColor: '#2b3139', timeVisible: true, secondsVisible: false },
      crosshair: {
        vertLine: { color: '#59616b', labelBackgroundColor: '#262d34' },
        horzLine: { color: '#59616b', labelBackgroundColor: '#262d34' },
      },
    });
    const isPositive = visible.at(-1).value >= 0;
    const color = isPositive ? '#0ecb81' : '#f6465d';
    const line = chart.addSeries(LineSeries, {
      color,
      lineWidth: 2,
      priceLineVisible: true,
      lastValueVisible: true,
      priceFormat: {
        type: 'custom',
        minMove: 0.01,
        formatter: (value) => `${value.toFixed(2)} ${currency}`,
      },
    });
    line.setData(visible.map(({ time, value }) => ({ time, value })));
    createSeriesMarkers(line, visible.map(({ time, trade }) => ({
      time,
      position: Number(trade.pnl) >= 0 ? 'aboveBar' : 'belowBar',
      color: Number(trade.pnl) >= 0 ? '#0ecb81' : '#f6465d',
      shape: Number(trade.pnl) >= 0 ? 'arrowUp' : 'arrowDown',
      text: trade.symbol,
    })));
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [currency, visible]);

  return <section className="panel chart-panel" aria-labelledby="pnl-chart-title">
    <div className="panel-heading chart-heading">
      <div>
        <div className="eyebrow">PERFORMANCE</div>
        <h2 id="pnl-chart-title">Realized P&amp;L</h2>
      </div>
      <div className="range-switch" role="group" aria-label="P&amp;L chart range">
        {Object.keys(ranges).map((value) => <button key={value} type="button"
          className={range === value ? 'range-button active' : 'range-button'}
          aria-pressed={range === value} onClick={() => onRangeChange(value)}>{value}</button>)}
      </div>
    </div>
    {visible.length < 2
      ? <div className="chart-empty"><span className="chart-empty-rule" />
        <span>{points.length < 2 ? 'Two or more closed trades are needed to draw a realized P&L curve.' : `No closed trade data in the selected ${range} range.`}</span></div>
      : <div ref={hostRef} className="chart-host" aria-label="Cumulative realized profit and loss from closed trades" />}
    <div className="chart-attribution">Chart data: your closed trades · <a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">TradingView Lightweight Charts™</a></div>
  </section>;
}
