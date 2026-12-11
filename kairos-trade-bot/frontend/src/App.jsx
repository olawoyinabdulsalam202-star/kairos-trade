import { useCallback, useEffect, useMemo, useState } from 'react';
import { api } from './api.js';
import { supabase, supabaseConfigMissing } from './supabase.js';
import { localDayStart, realizedPnl, winRate } from './metrics.js';
import { PnlChart } from './PnlChart.jsx';
import { PriceChart } from './PriceChart.jsx';
import { Icon } from './icons.jsx';

const DEFAULT_SETTINGS = {
  exchange_key_id: null,
  symbols: ['BTC/USDT', 'ETH/USDT'],
  timeframe: '15m',
  stop_loss_pct: 1.5,
  take_profit_pct: 3,
  risk_per_trade_pct: 1,
  max_position_pct: 20,
  max_open_trades: 3,
  daily_loss_limit: 300,
  min_score: 70,
  mode: 'demo',
  enabled: false,
  emergency_stop: false,
};

const NAV = [
  { path: '/dashboard', label: 'Overview', icon: 'overview' },
  { path: '/settings', label: 'Settings', icon: 'settings' },
  { path: '/plans', label: 'Plan', icon: 'plans' },
];
const SETTINGS_FIELDS = [
  'exchange_key_id', 'symbols', 'timeframe', 'stop_loss_pct', 'take_profit_pct',
  'risk_per_trade_pct', 'max_position_pct', 'max_open_trades', 'daily_loss_limit',
  'min_score', 'mode', 'enabled', 'emergency_stop',
];

function settingsRequestPayload(settings, overrides = {}) {
  const source = { ...settings, ...overrides };
  return Object.fromEntries(SETTINGS_FIELDS.map((field) => [field, source[field]]));
}

function navigate(path) {
  if (window.location.pathname !== path) window.history.pushState({}, '', path);
  window.dispatchEvent(new PopStateEvent('popstate'));
}

function money(value, currency = 'USDT') {
  if (!Number.isFinite(Number(value))) return '—';
  return `${Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ${currency}`;
}

function price(value) {
  if (!Number.isFinite(Number(value))) return '—';
  return Number(value).toLocaleString(undefined, { maximumFractionDigits: 8 });
}

function dateTime(value) {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString(undefined, {
    month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit',
  });
}

function initials(email = '') {
  return email.trim().slice(0, 1).toUpperCase() || 'K';
}

function App() {
  const [session, setSession] = useState(null);
  const [authReady, setAuthReady] = useState(false);
  const [authError, setAuthError] = useState('');
  const [path, setPath] = useState(window.location.pathname);
  const [toast, setToast] = useState('');

  useEffect(() => {
    const updatePath = () => setPath(window.location.pathname);
    window.addEventListener('popstate', updatePath);
    return () => window.removeEventListener('popstate', updatePath);
  }, []);

  useEffect(() => {
    if (supabaseConfigMissing) {
      setAuthReady(true);
      return undefined;
    }
    let active = true;
    supabase.auth.getSession().then(({ data, error }) => {
      if (!active) return;
      if (error) setAuthError('Could not restore your sign-in session. Please sign in again.');
      setSession(data?.session || null);
      setAuthReady(true);
    }).catch(() => {
      if (active) {
        setAuthError('Could not restore your sign-in session. Please sign in again.');
        setAuthReady(true);
      }
    });
    const { data: { subscription } } = supabase.auth.onAuthStateChange((_event, nextSession) => {
      setSession(nextSession);
      setAuthError('');
    });
    return () => {
      active = false;
      subscription.unsubscribe();
    };
  }, []);

  useEffect(() => {
    if (!toast) return undefined;
    const timer = window.setTimeout(() => setToast(''), 4500);
    return () => window.clearTimeout(timer);
  }, [toast]);

  if (!authReady) return <LoadingScreen label="Checking session" />;
  if (supabaseConfigMissing) return <ConfigurationScreen />;
  if (authError && !session) return <AuthScreen initialError={authError} />;
  if (!session) return <AuthScreen />;

  return <Workspace key={session.user.id} session={session} path={path} onNavigate={navigate}
    onSignOut={async () => { await supabase.auth.signOut(); navigate('/'); }}
    toast={toast} setToast={setToast} />;
}

function LoadingScreen({ label }) {
  return <main className="standalone-screen"><Brand/><div className="loading-line"><span className="status-dot pulse"/>{label}</div></main>;
}

function Brand({ compact = false }) {
  return <div className={compact ? 'brand brand-compact' : 'brand'} aria-label="Kairos Trade">
    <span className="brand-mark" aria-hidden="true"><i/><b/><em/></span>
    <span className="brand-word">KAIROS<span>TRADE</span></span>
  </div>;
}

function ConfigurationScreen() {
  return <main className="standalone-screen config-screen">
    <Brand />
    <section className="auth-panel">
      <div className="eyebrow">SETUP REQUIRED</div>
      <h1>Connect the app to your services</h1>
      <p className="muted">The dashboard reads the project <code>.env</code>. It uses <code>SUPABASE_URL</code> for the project URL. Add the public Supabase anon/publishable key as <code>VITE_SUPABASE_ANON_KEY</code>, then restart Vite.</p>
      <pre>VITE_API_BASE_URL=http://127.0.0.1:8000{`\n`}VITE_SUPABASE_ANON_KEY=your-public-anon-key</pre>
      <p className="small muted">The browser key is public by design. Never copy <code>SUPABASE_SERVICE_KEY</code> or <code>MASTER_KEY</code> into a VITE variable.</p>
    </section>
  </main>;
}

function AuthScreen({ initialError = '' }) {
  const [mode, setMode] = useState('signin');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(initialError);
  const [notice, setNotice] = useState('');

  async function submit(event) {
    event.preventDefault();
    setBusy(true); setError(''); setNotice('');
    try {
      if (mode === 'signup') {
        const { data, error: resultError } = await supabase.auth.signUp({ email: email.trim(), password });
        if (resultError) throw resultError;
        if (!data.session) setNotice('Check your email to confirm the new account, then return here to sign in.');
      } else {
        const { error: resultError } = await supabase.auth.signInWithPassword({ email: email.trim(), password });
        if (resultError) throw resultError;
      }
    } catch (submitError) {
      setError(submitError?.message || 'Sign-in failed. Check your details and try again.');
    } finally { setBusy(false); }
  }

  async function googleSignIn() {
    setBusy(true); setError('');
    try {
      const { error: resultError } = await supabase.auth.signInWithOAuth({
        provider: 'google',
        options: { redirectTo: `${window.location.origin}/dashboard` },
      });
      if (resultError) throw resultError;
    } catch (signInError) {
      setError(signInError.message || 'Google sign-in could not be started.');
      setBusy(false);
    }
  }

  return <main className="auth-layout">
    <aside className="auth-aside">
      <Brand />
      <div className="auth-aside-copy">
        <div className="eyebrow">KAIROS TRADE · CONTROL ROOM</div>
        <h1>See every position.<br/><span>Stay in control.</span></h1>
        <p>One place for bot status, risk controls, and the trades your account actually made.</p>
      </div>
      <div className="auth-risk-note"><Icon name="shield" size={17}/> Trading involves risk. Losses are possible. No result is guaranteed.</div>
    </aside>
    <section className="auth-main">
      <div className="auth-panel">
        <div className="eyebrow">ACCOUNT ACCESS</div>
        <h2>{mode === 'signin' ? 'Sign in' : 'Create your account'}</h2>
        <p className="muted">{mode === 'signin' ? 'Continue to your Kairos dashboard.' : 'Your new account starts in demo mode.'}</p>
        {error && <div className="notice notice-error" role="alert">{error}</div>}
        {notice && <div className="notice notice-success" role="status">{notice}</div>}
        <button className="button button-secondary google-button" onClick={googleSignIn} disabled={busy} type="button">
          <span className="google-g" aria-hidden="true">G</span> Continue with Google
        </button>
        <div className="auth-divider"><span/>OR USE EMAIL<span/></div>
        <form onSubmit={submit} className="form-stack">
          <label>Email address<input type="email" autoComplete="email" required value={email}
            onChange={(event) => setEmail(event.target.value)} /></label>
          <label>Password<input type="password" minLength={8} autoComplete={mode === 'signin' ? 'current-password' : 'new-password'}
            required value={password} onChange={(event) => setPassword(event.target.value)} /></label>
          <button className="button button-primary full-width" type="submit" disabled={busy}>
            {busy ? 'Please wait…' : mode === 'signin' ? 'Sign in' : 'Create account'}
          </button>
        </form>
        <p className="auth-switch">{mode === 'signin' ? 'New to Kairos?' : 'Already have an account?'}
          {' '}<button type="button" className="text-button" onClick={() => { setMode(mode === 'signin' ? 'signup' : 'signin'); setError(''); setNotice(''); }}>
            {mode === 'signin' ? 'Create account' : 'Sign in'}
          </button>
        </p>
        <div className="auth-disclaimer">By continuing, you understand automated trading can lose money. Demo activity does not guarantee live results.</div>
      </div>
    </section>
  </main>;
}

function Workspace({ session, path, onNavigate, onSignOut, toast, setToast }) {
  const [profile, setProfile] = useState({ plan: 'demo', telegram_chat_id: null });
  const [settings, setSettings] = useState(DEFAULT_SETTINGS);
  const [status, setStatus] = useState({ status: 'offline', enabled: false, last_seen: null, halt_reason: null });
  const [trades, setTrades] = useState([]);
  const [loading, setLoading] = useState(true);
  const [dataReady, setDataReady] = useState(false);
  const [error, setError] = useState('');
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [confirm, setConfirm] = useState(null);
  const [pending, setPending] = useState(false);
  const [realtime, setRealtime] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [nextSettings, nextStatus, nextTrades, profileResponse] = await Promise.all([
        api('/settings'), api('/status'), api('/trades?limit=500'),
        supabase.from('profiles').select('plan,telegram_chat_id').eq('user_id', session.user.id).maybeSingle(),
      ]);
      if (profileResponse.error) throw new Error('Could not load account plan information.');
      setSettings({ ...DEFAULT_SETTINGS, ...nextSettings });
      setStatus(nextStatus);
      setTrades(Array.isArray(nextTrades) ? nextTrades : []);
      setProfile(profileResponse.data || { plan: 'demo', telegram_chat_id: null });
      setDataReady(true);
      setError('');
    } catch (loadError) {
      setError(loadError.message || 'Dashboard data could not be loaded.');
    } finally { setLoading(false); }
  }, [session.user.id]);

  useEffect(() => {
    let active = true;
    const safeRefresh = async () => { if (active) await refresh(); };
    safeRefresh();
    const timer = window.setInterval(safeRefresh, 30_000);
    const channel = supabase.channel(`kairos-${session.user.id}`)
      .on('postgres_changes', {
        event: '*', schema: 'public', table: 'trades', filter: `user_id=eq.${session.user.id}`,
      }, safeRefresh)
      .on('postgres_changes', {
        event: '*', schema: 'public', table: 'bot_heartbeats', filter: `user_id=eq.${session.user.id}`,
      }, safeRefresh)
      .subscribe((state) => setRealtime(state === 'SUBSCRIBED'));
    return () => {
      active = false;
      window.clearInterval(timer);
      supabase.removeChannel(channel);
    };
  }, [refresh, session.user.id]);

  useEffect(() => setMobileNavOpen(false), [path]);

  const currency = settings.symbols?.[0]?.split('/')[1] || 'USDT';
  const page = path === '/settings' ? 'settings' : path === '/plans' ? 'plans' : 'dashboard';
  const pageTitle = page === 'settings' ? 'Bot settings' : page === 'plans' ? 'Your plan' : 'Overview';
  const pageDescription = page === 'settings' ? 'Exchange access and risk limits for this account.'
    : page === 'plans' ? 'Plan access and available controls.' : 'Live account activity and bot controls.';

  async function runAction(action, successMessage) {
    setPending(true); setError(''); setConfirm(null);
    try {
      await action();
      await refresh();
      setToast(successMessage);
      return true;
    } catch (actionError) { setError(actionError.message || 'The action failed.'); return false; }
    finally { setPending(false); }
  }

  function requestStart() {
    const live = settings.mode === 'live';
    setConfirm({
      title: live ? 'Start live trading?' : 'Start demo bot?',
      body: live
        ? 'This starts real spot orders on your connected live exchange account. Confirm that your live key, order size, and stop-loss settings are correct.'
        : 'The bot will place orders on the connected demo exchange account.',
      actionLabel: live ? 'Confirm live start' : 'Start demo bot',
      danger: live,
      onConfirm: () => runAction(() => api('/bot/start', { method: 'POST', body: { confirm: live } }), live ? 'Live bot start requested.' : 'Demo bot start requested.'),
    });
  }

  function requestEmergencyStop() {
    setConfirm({
      title: 'Emergency stop',
      body: 'This disables the bot and sets the emergency-stop flag. It does not force-close existing positions.',
      actionLabel: 'Stop bot now', danger: true,
      onConfirm: () => runAction(() => api('/bot/emergency-stop', { method: 'POST' }), 'Emergency stop is active.'),
    });
  }

  function clearEmergencyStop() {
    setConfirm({
      title: 'Clear emergency stop?',
      body: 'This clears the stop flag but leaves the bot disabled. You must separately start it.',
      actionLabel: 'Clear stop flag', danger: false,
      onConfirm: () => runAction(() => api('/settings', {
        method: 'PUT', body: { ...settingsRequestPayload(settings, { emergency_stop: false, enabled: false }),
          confirm: settings.mode === 'live' },
      }), 'Emergency stop cleared; the bot remains off.'),
    });
  }

  const nav = <nav aria-label="Main navigation" className="primary-nav">
    {NAV.map((item) => <button key={item.path} type="button"
      className={page === item.path.slice(1) ? 'nav-item selected' : 'nav-item'}
      aria-current={page === item.path.slice(1) ? 'page' : undefined}
      onClick={() => onNavigate(item.path)}><Icon name={item.icon}/><span>{item.label}</span></button>)}
  </nav>;

  return <div className="app-shell">
    <aside className={mobileNavOpen ? 'sidebar mobile-open' : 'sidebar'}>
      <div className="sidebar-top"><Brand compact/><button className="icon-button mobile-close" type="button" aria-label="Close navigation" onClick={() => setMobileNavOpen(false)}><Icon name="close"/></button></div>
      <div className="sidebar-label">WORKSPACE</div>{nav}
      <div className="sidebar-spacer"/>
      <div className="sidebar-safety"><Icon name="shield" size={16}/><span>Risk first. No outcome is guaranteed.</span></div>
      <div className="user-card"><span className="avatar">{initials(session.user.email)}</span>
        <span className="user-meta"><b>{session.user.email}</b><small>{(profile.plan || 'demo').toUpperCase()} PLAN</small></span>
        <button className="icon-button signout" type="button" aria-label="Sign out" onClick={onSignOut}><Icon name="logout"/></button>
      </div>
    </aside>
    {mobileNavOpen && <button className="scrim" type="button" aria-label="Close navigation" onClick={() => setMobileNavOpen(false)}/>}
    <main className="main-shell">
      <header className="topbar">
        <button className="icon-button mobile-menu" aria-label="Open navigation" type="button" onClick={() => setMobileNavOpen(true)}><Icon name="menu"/></button>
        <div className="breadcrumb"><span>KAIROS</span><i>/</i>{pageTitle}</div>
      <div className="topbar-right"><span className="sync-state"><i className={realtime ? 'status-dot online' : 'status-dot'}/>{realtime ? 'REALTIME' : '30S POLL'}</span>
          <span className={`mode-tag ${settings.mode === 'live' ? 'mode-live' : ''}`}>{dataReady ? settings.mode?.toUpperCase() : '—'}</span>
          <button className="icon-button refresh-button" aria-label="Refresh data" title="Refresh data" type="button" onClick={refresh}><Icon name="refresh"/></button>
        </div>
      </header>
      <section className="page-content">
        <div className="page-heading"><div><div className="eyebrow">ACCOUNT / {page.toUpperCase()}</div><h1>{pageTitle}</h1><p>{pageDescription}</p></div>
          {page === 'dashboard' && <BotControls status={status} pending={pending || loading || !dataReady} onStart={requestStart}
            onStop={() => runAction(() => api('/bot/stop', { method: 'POST' }), 'Bot stopped.')}
            onEmergency={requestEmergencyStop} onClearEmergency={clearEmergencyStop}/>}</div>
        {error && <div className="notice notice-error page-notice" role="alert"><span>{error}</span><button type="button" className="text-button" onClick={() => setError('')}>Dismiss</button></div>}
        {loading ? <LoadingScreen label="Loading account data"/> : !dataReady
          ? <DataUnavailable message={error} onRetry={refresh}/>
          : page === 'settings'
          ? <SettingsPage settings={settings} profile={profile}
            currency={currency} telegramConnected={Boolean(profile.telegram_chat_id)} pending={pending}
            onAction={runAction} onRefresh={refresh}/>
          : page === 'plans'
            ? <PlansPage profile={profile}/>
            : <DashboardPage trades={trades} status={status} currency={currency} settings={settings}/>}
      </section>
      <footer className="app-footer"><span>Automated trading can lose money. No profit is guaranteed.</span><span>DATA REFRESHES EVERY 30 SEC · <a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">TRADINGVIEW CHARTS</a></span></footer>
    </main>
    {toast && <div className="toast" role="status"><span className="status-dot online"/>{toast}</div>}
    {confirm && <ConfirmDialog value={confirm} pending={pending} onCancel={() => setConfirm(null)}/>}
  </div>;
}

function BotControls({ status, pending, onStart, onStop, onEmergency, onClearEmergency }) {
  if (status.emergency_stop) return <div className="control-group"><span className="bot-state state-stopped"><i/>EMERGENCY STOP</span>
    <button className="button button-secondary" type="button" disabled={pending} onClick={onClearEmergency}>Clear stop</button></div>;
  if (status.enabled) return <div className="control-group"><span className={status.status === 'online' ? 'bot-state state-running' : 'bot-state state-stopped'}>
    <i/>{status.status === 'online' ? 'BOT ONLINE' : `BOT ENABLED · ${String(status.status || 'WORKER OFFLINE').toUpperCase()}`}</span>
    {status.status !== 'online' && <span className="small muted">The backend worker must be running to execute trades.</span>}
    <button className="button button-secondary" type="button" disabled={pending} onClick={onStop}>Stop bot</button>
    <button className="button button-danger" type="button" disabled={pending} onClick={onEmergency}>Emergency stop</button></div>;
  return <div className="control-group"><span className="bot-state"><i/>BOT OFF</span>
    <button className="button button-primary" type="button" disabled={pending} onClick={onStart}>Start bot</button></div>;
}

function DashboardPage({ trades, status, currency, settings }) {
  const [range, setRange] = useState('30D');
  const closed = trades.filter((trade) => trade.status === 'closed');
  const open = trades.filter((trade) => trade.status === 'open');
  const start = localDayStart();
  const now = Date.now();
  const dailyPnl = realizedPnl(closed, (trade) => trade.closed_at && Date.parse(trade.closed_at) >= start && Date.parse(trade.closed_at) <= now);
  const totalPnl = realizedPnl(closed);
  const rate = winRate(trades);
  const exposure = open.reduce((sum, trade) => sum + Number(trade.entry || 0) * Number(trade.qty || 0), 0);
  const latest = [...trades].sort((a, b) => Date.parse(b.opened_at) - Date.parse(a.opened_at)).slice(0, 8);
  const quote = currency;
  const winText = rate === null ? '—' : `${rate.toFixed(1)}%`;

  return <div className="dashboard-grid">
    <div className="metric-strip">
      <Metric label="TODAY'S REALIZED P&L" value={money(dailyPnl, quote)} tone={dailyPnl > 0 ? 'positive' : dailyPnl < 0 ? 'negative' : ''} detail="Closed trades · local day · loaded rows"/>
      <Metric label="RECORDED REALIZED P&L" value={money(totalPnl, quote)} tone={totalPnl > 0 ? 'positive' : totalPnl < 0 ? 'negative' : ''} detail={`${closed.length} closed · up to 500 rows`}/>
      <Metric label="OPEN EXPOSURE" value={open.length ? money(exposure, quote) : `0.00 ${quote}`} detail={`${open.length} open ${open.length === 1 ? 'position' : 'positions'} · entry value`}/>
      <Metric label="WIN RATE" value={winText} detail={rate === null ? 'No closed trades yet' : `${closed.length} closed in loaded rows`}/>
    </div>

    {status.halt_reason && <div className="halt-banner"><Icon name="shield"/><div><b>Bot halted</b><span>{status.halt_reason}</span></div></div>}
    <PriceChart symbols={settings.symbols} timeframe={settings.timeframe} trades={trades}/>
    <PnlChart trades={trades} range={range} onRangeChange={setRange} currency={quote}/>

    <section className="panel positions-panel">
      <div className="panel-heading"><div><div className="eyebrow">SAVED OPEN TRADES</div><h2>Open positions <span className="count-badge">{open.length}</span></h2></div>
        <span className="small muted">Latest 500 records · stops from saved rows</span></div>
      {open.length ? <div className="table-scroll"><table><thead><tr><th>Market</th><th>Side</th><th>Quantity</th><th>Entry</th><th>Stop-loss</th><th>Take-profit</th><th>Mode</th><th>Opened</th></tr></thead>
        <tbody>{open.map((trade) => <tr key={trade.id}><td className="symbol-cell">{trade.symbol}</td><td>BUY</td><td className="numeric">{price(trade.qty)}</td><td className="numeric">{price(trade.entry)}</td><td className="numeric stop-cell">{price(trade.stop_loss)}</td><td className="numeric">{price(trade.take_profit)}</td><td><span className={`mode-tag table-mode ${trade.mode === 'live' ? 'mode-live' : ''}`}>{trade.mode}</span></td><td>{dateTime(trade.opened_at)}</td></tr>)}</tbody></table></div>
        : <EmptyState title="No open positions" detail="Open positions will appear here after the bot enters a trade."/>}
    </section>

    <section className="panel activity-panel">
      <div className="panel-heading"><div><div className="eyebrow">LATEST RECORDS</div><h2>Trade activity</h2></div><span className="small muted">{trades.length} records loaded</span></div>
      {latest.length ? <div className="table-scroll"><table><thead><tr><th>Market</th><th>Status</th><th>Entry</th><th>Exit</th><th>Realized P&amp;L</th><th>Exit reason</th><th>Closed / opened</th></tr></thead>
        <tbody>{latest.map((trade) => <tr key={trade.id}><td className="symbol-cell">{trade.symbol}</td><td><StatusTag status={trade.status}/></td><td className="numeric">{price(trade.entry)}</td><td className="numeric">{trade.exit == null ? '—' : price(trade.exit)}</td><td className={`numeric ${trade.pnl > 0 ? 'positive' : trade.pnl < 0 ? 'negative' : ''}`}>{trade.pnl == null ? '—' : money(trade.pnl, quote)}</td><td>{trade.exit_reason || '—'}</td><td>{dateTime(trade.closed_at || trade.opened_at)}</td></tr>)}</tbody></table></div>
        : <EmptyState title="No trade activity yet" detail="This table will show trades saved by your bot."/>}
    </section>
    <div className="disclosure"><Icon name="shield" size={16}/><span>Trading can result in losses. Past trade outcomes do not predict future results. This dashboard reports recorded bot activity; it does not guarantee that exchange data is current.</span></div>
  </div>;
}

function Metric({ label, value, tone = '', detail }) {
  return <article className="metric"><div className="eyebrow">{label}</div><strong className={tone}>{value}</strong><span>{detail}</span></article>;
}

function StatusTag({ status }) {
  return <span className={`status-tag ${status === 'open' ? 'tag-open' : 'tag-closed'}`}><i/>{status}</span>;
}

function EmptyState({ title, detail }) {
  return <div className="empty-state"><span className="empty-line"/><div><b>{title}</b><p>{detail}</p></div></div>;
}

function DataUnavailable({ message, onRetry }) {
  return <section className="panel data-unavailable"><Icon name="activity" size={22}/>
    <h2>Account data unavailable</h2><p>{message || 'Kairos could not load your account data.'}</p>
    <button className="button button-secondary" type="button" onClick={onRetry}>Retry</button>
  </section>;
}

function SettingsPage({ settings, profile, currency, telegramConnected, pending, onAction, onRefresh }) {
  const [form, setForm] = useState({ ...DEFAULT_SETTINGS, ...settings });
  const [keys, setKeys] = useState([]);
  const [keyForm, setKeyForm] = useState({ exchange: 'bybit', mode: settings.mode || 'demo', key: '', secret: '' });
  const [savingKey, setSavingKey] = useState(false);
  const [localError, setLocalError] = useState('');
  const [telegramBusy, setTelegramBusy] = useState(false);
  const [telegramUrl, setTelegramUrl] = useState('');
  const [settingsSaved, setSettingsSaved] = useState(false);
  const [keySaveMessage, setKeySaveMessage] = useState('');
  const [telegramStatus, setTelegramStatus] = useState(null);
  const [telegramStatusError, setTelegramStatusError] = useState(false);

  const settingsSignature = JSON.stringify(settings);
  // Refreshes with identical saved values must not wipe edits the user is still making.
  useEffect(() => { setForm({ ...DEFAULT_SETTINGS, ...settings }); }, [settingsSignature]); // eslint-disable-line react-hooks/exhaustive-deps

  const loadKeys = useCallback(async () => {
    const listed = await api('/exchange-keys');
    const result = Array.isArray(listed) ? listed : [];
    setKeys(result);
    return result;
  }, []);
  useEffect(() => { loadKeys().catch((loadError) => setLocalError(loadError.message)); }, [loadKeys]);
  useEffect(() => {
    let active = true;
    api('/telegram/status').then((result) => {
      if (active) setTelegramStatus(result);
    }).catch(() => {
      if (active) setTelegramStatusError(true);
    });
    return () => { active = false; };
  }, []);

  const selectedModeKeys = useMemo(() => keys.filter((item) => item.mode === form.mode), [form.mode, keys]);
  const canUseLive = ['pro', 'elite'].includes(profile.plan);

  function changeField(name, value) {
    setForm((current) => ({ ...current, [name]: value }));
    setSettingsSaved(false);
  }

  async function saveSettings(event) {
    event.preventDefault(); setLocalError('');
    if (form.mode === 'live' && !form.exchange_key_id) {
      setLocalError('Select a saved live exchange key before saving live settings.');
      return;
    }
    const { symbolsText, ...config } = form;
    const payload = {
      ...settingsRequestPayload(config),
      symbols: String(symbolsText ?? (form.symbols || []).join(',')).split(',').map((item) => item.trim()).filter(Boolean),
      exchange_key_id: form.exchange_key_id || null,
      stop_loss_pct: Number(form.stop_loss_pct), take_profit_pct: Number(form.take_profit_pct),
      risk_per_trade_pct: Number(form.risk_per_trade_pct), max_position_pct: Number(form.max_position_pct),
      max_open_trades: Number(form.max_open_trades), daily_loss_limit: Number(form.daily_loss_limit),
      min_score: Number(form.min_score), enabled: Boolean(settings.enabled),
      emergency_stop: Boolean(settings.emergency_stop), confirm: false,
    };
    if (payload.mode === 'live') {
      if (!canUseLive) { setLocalError('Live mode requires a Pro or Elite plan.'); return; }
      const accepted = window.confirm('Save LIVE settings? The connected account may place real spot orders when the bot is started.');
      if (!accepted) return;
      payload.confirm = true;
    }
    const succeeded = await onAction(() => api('/settings', { method: 'PUT', body: payload }), 'Settings saved.');
    if (!succeeded) return;
    await onRefresh();
    setSettingsSaved(true);
  }

  async function saveKey(event) {
    event.preventDefault(); setSavingKey(true); setLocalError('');
    try {
      const live = keyForm.mode === 'live';
      if (live && !canUseLive) throw new Error('Live exchange keys require a Pro or Elite plan.');
      if (live && !window.confirm('Validate and save a LIVE trading key? The key must have trading permission only and withdrawals disabled.')) return;
      const savedKey = await api('/exchange-keys', { method: 'POST', body: { ...keyForm, confirm: live } });
      setKeyForm((current) => ({ ...current, key: '', secret: '' }));
      await loadKeys();
      if (savedKey.mode === form.mode) {
        setForm((current) => ({ ...current, exchange_key_id: savedKey.id }));
        setSettingsSaved(false);
        setKeySaveMessage(`${savedKey.mode.toUpperCase()} key saved and selected. Save settings to attach it to the bot.`);
      } else {
        setKeySaveMessage(`${savedKey.mode.toUpperCase()} key saved. Switch to ${savedKey.mode} mode and select it to use it.`);
      }
    } catch (saveError) { setLocalError(saveError.message || 'Exchange key could not be saved.'); }
    finally { setSavingKey(false); }
  }

  async function removeKey(id) {
    if (!window.confirm('Delete this saved exchange key? The bot will no longer be able to use it.')) return;
    const succeeded = await onAction(() => api(`/exchange-keys/${id}`, { method: 'DELETE' }), 'Exchange key deleted.');
    if (!succeeded) return;
    if (form.exchange_key_id === id) changeField('exchange_key_id', '');
    await loadKeys(); await onRefresh();
  }

  async function telegramAction() {
    setTelegramBusy(true); setLocalError('');
    try {
      if (telegramConnected) {
        if (!window.confirm('Disconnect Telegram alerts from this account?')) return;
        await api('/telegram', { method: 'DELETE' });
        await onRefresh();
      } else {
        const result = await api('/telegram/connect', { method: 'POST' });
        setTelegramUrl(result.url);
        setLocalError('Link expires in 10 minutes. Open Telegram and press Start, then refresh this page.');
      }
    } catch (telegramError) { setLocalError(telegramError.message || 'Telegram action failed.'); }
    finally { setTelegramBusy(false); }
  }

  return <div className="settings-layout">
    {localError && <div className="notice notice-error" role="alert">{localError}</div>}
    <form className="panel settings-panel" onSubmit={saveSettings}>
      <div className="panel-heading"><div><div className="eyebrow">EXECUTION</div><h2>Bot configuration</h2></div>
        <span className={`mode-tag ${form.mode === 'live' ? 'mode-live' : ''}`}>{form.mode.toUpperCase()}</span></div>
      <div className="settings-grid">
        <label>Account mode<select value={form.mode} onChange={(event) => {
          const mode = event.target.value;
          changeField('mode', mode);
          changeField('exchange_key_id', keys.find((item) => item.mode === mode)?.id || '');
        }}>
          <option value="demo">Demo exchange</option>
          <option value="live" disabled={!canUseLive}>Live spot {!canUseLive ? '· Pro/Elite' : ''}</option>
        </select><small>Live mode is still checked by the API and worker.</small></label>
        <label>Saved key<select value={form.exchange_key_id || ''} onChange={(event) => changeField('exchange_key_id', event.target.value)}>
          <option value="">Select a {form.mode} key</option>
          {selectedModeKeys.map((key) => <option key={key.id} value={key.id}>{key.exchange.toUpperCase()} ·••••{key.last4}</option>)}
        </select><small>Only keys saved for {form.mode} mode can be selected.</small></label>
        <label>Markets<input value={form.symbolsText ?? (form.symbols || []).join(', ')} onChange={(event) => setForm((current) => ({ ...current, symbolsText: event.target.value }))} placeholder="BTC/USDT, ETH/USDT" required/><small>Comma-separated spot markets sharing one quote asset.</small></label>
        <label>Timeframe<select value={form.timeframe} onChange={(event) => changeField('timeframe', event.target.value)}>
          {['5m', '15m', '30m', '1h', '4h'].map((value) => <option key={value}>{value}</option>)}
        </select></label>
        <label>Stop-loss (%)<input type="number" min="0.01" max="49.99" step="0.01" required value={form.stop_loss_pct} onChange={(event) => changeField('stop_loss_pct', event.target.value)}/></label>
        <label>Take-profit (%)<input type="number" min="0.01" step="0.01" required value={form.take_profit_pct} onChange={(event) => changeField('take_profit_pct', event.target.value)}/>
          {form.mode === 'live' && <small>Bybit live take-profit is monitored by the worker.</small>}</label>
        <label>Risk per trade (%)<input type="number" min="0.01" max="5" step="0.01" required value={form.risk_per_trade_pct} onChange={(event) => changeField('risk_per_trade_pct', event.target.value)}/></label>
        <label>Max position (% equity)<input type="number" min="0.01" max="100" step="0.1" required value={form.max_position_pct} onChange={(event) => changeField('max_position_pct', event.target.value)}/></label>
        <label>Maximum open trades<input type="number" min="1" max="10" step="1" required value={form.max_open_trades} onChange={(event) => changeField('max_open_trades', event.target.value)}/></label>
        <label>Daily loss limit ({currency})<input type="number" min="0.01" step="0.01" required value={form.daily_loss_limit} onChange={(event) => changeField('daily_loss_limit', event.target.value)}/></label>
        <label>Minimum signal score<input type="number" min="0" max="100" step="1" required value={form.min_score} onChange={(event) => changeField('min_score', event.target.value)}/></label>
      </div>
      <div className="form-actions"><div className="small muted">
        {(form.exchange_key_id || '') !== (settings.exchange_key_id || '')
          ? 'Key selected but not attached yet. Press Save settings, then Start bot.'
          : "Changes apply on the worker's next settings poll."}
      </div>
        <button className="button button-primary" type="submit" disabled={pending}>{settingsSaved ? 'Settings saved' : 'Save settings'}</button></div>
    </form>

    <section className="panel settings-panel">
      <div className="panel-heading"><div><div className="eyebrow">CREDENTIALS</div><h2>Exchange keys</h2></div><span className="small muted">Encrypted on server</span></div>
      <p className="settings-intro">Keys are checked for trading access and withdrawal permissions before they are stored. The full key is never returned after saving.</p>
      {keys.length > 0 && <div className="key-list">{keys.map((item) => <div className="key-row" key={item.id}>
        <span className="key-exchange">{item.exchange.toUpperCase()}</span><span className={`mode-tag ${item.mode === 'live' ? 'mode-live' : ''}`}>{item.mode}</span>
        <span className="key-mask">•••• {item.last4}</span><span className="key-date">Added {dateTime(item.created_at)}</span>
        <button type="button" className="text-button danger-text" onClick={() => removeKey(item.id)}>Delete</button>
      </div>)}</div>}
      {!keys.length && <EmptyState title="No exchange keys saved" detail="Add a demo key to start with the exchange test environment."/>}
      <form className="key-form" onSubmit={saveKey}>
        <div className="eyebrow">ADD KEY</div>
        <div className="key-form-grid">
          <label>Exchange<select value={keyForm.exchange} onChange={(event) => setKeyForm({ ...keyForm, exchange: event.target.value })}><option value="bybit">Bybit</option><option value="binance">Binance</option></select></label>
          <label>Key mode<select value={keyForm.mode} onChange={(event) => setKeyForm({ ...keyForm, mode: event.target.value })}><option value="demo">Demo</option><option value="live" disabled={!canUseLive}>Live {!canUseLive ? '· Pro/Elite' : ''}</option></select></label>
          <label>API key<input type="password" autoComplete="off" required maxLength="512" value={keyForm.key} onChange={(event) => setKeyForm({ ...keyForm, key: event.target.value })}/></label>
          <label>API secret<input type="password" autoComplete="new-password" required maxLength="512" value={keyForm.secret} onChange={(event) => setKeyForm({ ...keyForm, secret: event.target.value })}/></label>
        </div>
        {keyForm.mode === 'live' && <div className="notice notice-warning"><Icon name="lock" size={16}/> Live keys require Pro or Elite, trading-only permissions, and withdrawals disabled.</div>}
        <div className="form-actions"><span className="small muted">Fields clear after a successful save.</span><button className="button button-secondary" type="submit" disabled={savingKey}>{savingKey ? 'Checking key…' : 'Validate and save key'}</button></div>
      </form>
      {keySaveMessage && <div className="notice notice-warning" role="status">{keySaveMessage}</div>}
    </section>

    <section className="panel settings-panel telegram-panel">
      <div className="panel-heading"><div><div className="eyebrow">ALERTS</div><h2>Telegram notifications</h2></div>
        <span className={telegramConnected ? 'bot-state state-running' : 'bot-state'}><i/>{telegramConnected ? 'CONNECTED' : 'NOT CONNECTED'}</span></div>
      <p className="settings-intro">Link your Telegram chat for bot start, trade, protection, and error alerts.</p>
      {telegramStatus && telegramStatus.delivery !== 'polling' && (!telegramStatus.webhook_configured || !telegramStatus.webhook_uses_https || !telegramStatus.webhook_route_matches || telegramStatus.last_webhook_error_code) &&
        <div className="notice notice-warning" role="status">
          Telegram delivery needs attention: {!telegramStatus.webhook_configured ? 'no webhook is registered.'
            : !telegramStatus.webhook_uses_https || !telegramStatus.webhook_route_matches ? 'the registered webhook URL is not the expected secure API route.'
              : `the webhook endpoint returned HTTP ${telegramStatus.last_webhook_error_code}.`}
          {telegramStatus.pending_updates > 0 && ` ${telegramStatus.pending_updates} update(s) are waiting.`}
        </div>}
      {telegramStatusError && <p className="small muted" role="status">Telegram delivery status could not be checked. The API server must be able to reach Telegram.</p>}
      <button className="button button-secondary" type="button" disabled={telegramBusy} onClick={telegramAction}>
        {telegramBusy ? 'Please wait…' : telegramConnected ? 'Disconnect Telegram' : 'Connect Telegram'}
      </button>
      {telegramUrl && !telegramConnected && <a className="telegram-link" href={telegramUrl} target="_blank" rel="noreferrer">Open Telegram link</a>}
    </section>
    <div className="disclosure"><Icon name="shield" size={16}/><span>Trading settings control real orders when Live mode is selected and the bot is started. Review stop-loss and daily loss limits before enabling.</span></div>
  </div>;
}

function PlansPage({ profile }) {
  const plans = [
    { id: 'demo', name: 'Demo', summary: 'Test the bot against an exchange demo account.', points: ['Demo exchange keys only', 'Live mode unavailable'] },
    { id: 'pro', name: 'Pro', summary: 'Connect an eligible live spot account when enabled.', points: ['Demo and live keys', 'Live mode still requires confirmation'] },
    { id: 'elite', name: 'Elite', summary: 'Live spot access with the same account-level safeguards.', points: ['Demo and live keys', 'Live mode still requires confirmation'] },
  ];
  return <div className="plans-layout">
    <div className="notice notice-warning"><Icon name="lock" size={16}/> Plan changes and payments are not connected yet. The billing phase will add checkout; these cards do not change your account plan.</div>
    <div className="plan-grid">{plans.map((plan) => <article key={plan.id} className={`panel plan-card ${profile.plan === plan.id ? 'current-plan' : ''}`}>
      <div className="plan-top"><span className="eyebrow">{plan.id === 'demo' ? 'TEST ENVIRONMENT' : 'LIVE ELIGIBILITY'}</span>{profile.plan === plan.id && <span className="current-tag">CURRENT</span>}</div>
      <h2>{plan.name}</h2><p>{plan.summary}</p><ul>{plan.points.map((point) => <li key={point}><span className="list-check">✓</span>{point}</li>)}</ul>
      <button className={profile.plan === plan.id ? 'button button-secondary full-width' : 'button button-quiet full-width'} disabled type="button">{profile.plan === plan.id ? 'Current plan' : 'Plan changes unavailable'}</button>
    </article>)}</div>
    <p className="small muted plan-footnote">A Pro or Elite label alone does not turn on live trading. Server flag, matching live key, explicit confirmation, and account settings are checked independently.</p>
  </div>;
}

function ConfirmDialog({ value, pending, onCancel }) {
  return <div className="dialog-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !pending) onCancel(); }}>
    <section className="confirm-dialog" role="alertdialog" aria-modal="true" aria-labelledby="confirm-title" aria-describedby="confirm-body">
      <div className={value.danger ? 'dialog-icon danger-icon' : 'dialog-icon'}><Icon name={value.danger ? 'shield' : 'activity'} size={21}/></div>
      <h2 id="confirm-title">{value.title}</h2><p id="confirm-body">{value.body}</p>
      <div className="dialog-actions"><button className="button button-secondary" type="button" onClick={onCancel} disabled={pending}>Cancel</button>
        <button className={value.danger ? 'button button-danger' : 'button button-primary'} type="button" onClick={value.onConfirm} disabled={pending}>{pending ? 'Working…' : value.actionLabel}</button></div>
    </section>
  </div>;
}

export default App;
