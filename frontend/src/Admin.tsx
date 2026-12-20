import { useEffect, useRef, useState } from 'react';
import './admin.css';

const labels = {
  open: 'Open',
  in_progress: 'In progress',
  resolved: 'Resolved',
  promoted_to_kb: 'Published',
};
type Status = keyof typeof labels;
type Ticket = {
  cluster_id: string;
  canonical_title: string;
  issue_summary: string;
  status: Status;
  category: string;
  updated_at: string;
  ticket_count: number;
  staff_resolution: string;
};
type RefreshIssue = { kind: string; url: string; reason: string; retained?: boolean };
type Run = {
  issues?: RefreshIssue[];
  save_warning?: string;
  failure_reason?: string;
  status: string;
  stage?: string;
  source?: string;
  started?: string;
  finished?: string;
  pages?: number;
  stage_started?: string;
  crawl_failed?: boolean;
  crawl_error?: string;
  new_pages?: number;
  added?: number;
  modified?: number;
  repairs?: number;
  removed?: number;
  pdf_total?: number;
  extract_done?: number;
  extract_total?: number;
  vector_done?: number;
  vector_total?: number;
  generated?: number;
  reused?: number;
  scanned?: number;
  queued?: number;
  failed_pages?: number;
  missing_pages?: number;
  pdf_checked?: number;
  pdf_failed?: number;
  done?: number;
  total?: number;
  unchanged?: number;
  changed?: number;
  stats?: { child_chunks_upserted: number; stale_points_deleted: number };
};
type Budget = {used: Record<string, number>; limits: Record<string, number>; alerts: string[]};
const quotaLabels: Record<string, string> = {
  rpm: 'requests/min', requests: 'requests today', nano_usd: 'estimated spend today',
  tpm: 'tokens/min', tokens: 'tokens today',
};
function ProviderUsage({budgets}: {budgets?: Record<string, Budget>}) {
  if (!budgets?.deepseek || !budgets.groq) return <p role="alert">Provider usage unavailable.</p>;
  return (
    <section className="ab-card ab-budgets">
      <h2>Provider limits</h2>
      <small>Daily totals reset at midnight UTC. Estimates include reserved usage.</small>
      <div className="ab-budget-grid">
        {Object.entries(budgets).map(([name, {used, limits, alerts}]) => (
          <div key={name}>
            <b>{name === 'deepseek' ? 'DeepSeek' : 'Groq'}</b>
            {Object.entries(limits).map(([key, limit]) => {
              const format = (n: number) => key === 'nano_usd' ? '$' + (n / 1e9).toFixed(4) : fmt(n);
              return (
                <div className="ab-line" key={key}>
                  <small>{quotaLabels[key]}</small>
                  <span>{format(used[key])} / {format(limit)}</span>
                </div>
              );
            })}
            {alerts.length > 0 && (
              <p role="alert">{alerts.some(k => used[k] >= limits[k]) ? 'Limit reached' : 'At least 80% used'}
                {' · '}{alerts.map(k => quotaLabels[k]).join(', ')}</p>
            )}
            {used.pending > 0 && <small>{used.pending} awaiting confirmation or missing usage</small>}
          </div>
        ))}
      </div>
    </section>
  );
}

type ServiceHealth = {status: string; alerts: string[]; llm_route: string};
function ServiceNotice({health}: {health?: ServiceHealth}) {
  if (!health || health.status === 'ok') return null;
  const labels: Record<string, string> = {
    vectors: 'Vector index unavailable', parents: 'Parent documents unavailable',
    ingestion: 'Ingestion state unavailable', operations: 'Operational storage unavailable',
    ledger: 'Provider usage storage unavailable', stale: 'Health readings are stale',
  };
  return (
    <div role="alert">
      <b>{health.status === 'unavailable' ? 'Chat unavailable' : 'Service degraded'}</b>
      <div>{health.alerts.map(key => labels[key] || key.replaceAll('_', ' ')).join(' · ')}</div>
      {health.llm_route === 'fallback' && <div>Groq fallback selected</div>}
    </div>
  );
}

type Board = {
  health?: ServiceHealth;
  budgets?: Record<string, Budget>;
  clusters: Ticket[];
  collection: string;
  vectors: number | null;
  records: number;
  indexed: string;
  refresh: Run & { history: Run[]; daily: boolean; due?: number; last_success?: string };
  metrics: {
    total_queries: number;
    avg_latency_ms: number;
    cache_hit_rate_pct: number;
    guardrail_blocks: number;
    web_fallback_rate_pct: number;
    median_latency_ms: number;
    p95_latency_ms: number;
    intent_breakdown: Record<string, number>;
  };
};
const fmt = (n?: number | null) => (n == null ? '—' : n.toLocaleString('en-IN'));
const when = (s?: string | number) =>
  s
    ? new Date(s).toLocaleString('en-IN', {
        day: 'numeric',
        month: 'short',
        hour: 'numeric',
        minute: '2-digit',
      })
    : '—';
const pretty = (s: string) => s.replaceAll('_', ' ');
const icons = {
  grid: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  ticket: 'M3 5h18v5a2 2 0 0 0 0 4v5H3v-5a2 2 0 0 0 0-4z M14 6v2m0 3v2m0 3v2',
  db: 'M3 6a9 3.5 0 1 0 18 0a9 3.5 0 1 0-18 0 M3 6v12a9 3.5 0 0 0 18 0V6 M3 12a9 3.5 0 0 0 18 0',
  refresh: 'M20 10A8 8 0 0 0 6 6L3 9 M3 4v5h5 M4 14a8 8 0 0 0 14 4l3-3m0 5v-5h-5',
  check: 'M3 12a9 9 0 1 0 18 0 9 9 0 0 0-18 0 M8 12l3 3 5-6',
  chat: 'M3 4h18v13H9l-6 4z M8 9h8m-8 4h5',
  exit: 'M10 4H4v16h6 M10 12h11l-4-4m4 4-4 4',
  arrow: 'M9 6l6 6-6 6',
  close: 'M6 6l12 12M18 6 6 18',
  clock: 'M3 12a9 9 0 1 0 18 0 9 9 0 0 0-18 0 M12 7v5l3 2',
};
function Icon({ name }: { name: keyof typeof icons }) {
  return (
    <svg
      width="19"
      height="19"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
    >
      <path d={icons[name]} />
    </svg>
  );
}
function Brand() {
  return (
    <div className="ab-brand">
      <img src="/assets/SparkOrangeInk.svg" alt="" />
      AU Sahayak <span>Staff</span>
    </div>
  );
}
function duration(ms: number) {
  const sec = Math.max(0, Math.floor(ms / 1000));
  return [
    sec >= 3600 ? Math.floor(sec / 3600) + 'h' : '',
    sec >= 60 ? (Math.floor(sec / 60) % 60) + 'm' : '',
    (sec % 60) + 's',
  ]
    .filter(Boolean)
    .join(' ');
}
function Issues({ items }: { items: RefreshIssue[] }) {
  const [group, select] = useState('all');
  const groups = new Map<string, number>();
  for (const item of items) groups.set(item.reason, (groups.get(item.reason) || 0) + 1);
  const visible = items.filter((item) => group === 'all' || item.reason === group);
  return (
    <details className="ab-issues">
      <summary>View failure details ({items.length})</summary>
      <select aria-label="Filter by failure reason" value={group} onChange={(e) => select(e.target.value)}>
        <option value="all">All reasons</option>
        {[...groups].map(([reason, count]) => (
          <option key={reason} value={reason}>
            {reason} ({count})
          </option>
        ))}
      </select>
      <div className="ab-issue-list">
        {visible.map((item, i) => (
          <article key={i}>
            <strong>
              {item.kind} · {item.reason}
            </strong>
            {item.url.startsWith('https://www.au.bank.in/') ? (
              <a href={item.url} target="_blank" rel="noopener noreferrer">
                {item.url}
              </a>
            ) : (
              <small>{item.url}</small>
            )}
            {item.retained && <small>Previous verified copy retained</small>}
          </article>
        ))}
      </div>
    </details>
  );
}
function Activity({ run: r }: { run: Run }) {
  const active = r.status === 'running';
  const [now, tick] = useState(Date.now);
  useEffect(() => {
    if (!active) return;
    tick(Date.now());
    const t = setInterval(() => tick(Date.now()), 1000);
    return () => clearInterval(t);
  }, [active, r.started]);
  const stages: Record<string, [number | undefined, number | undefined, string]> = {
    'Checking AU pages': [r.scanned, r.queued, 'pages'],
    'Checking PDFs': [r.pdf_checked, r.pdf_total, 'PDF checks'],
    'Extracting documents': [r.extract_done, r.extract_total, 'PDFs extracted'],
    'Checking stored vectors': [r.vector_done, r.vector_total, 'vectors checked'],
    'Embedding changes': [r.done, r.total, 'vectors prepared'],
  };
  const [done = 0, total = 0, unit] = stages[r.stage || ''] || [];
  const elapsed = r.started ? (r.finished ? Date.parse(r.finished) : now) - Date.parse(r.started) : 0;
  const stageMs = r.stage_started ? now - Date.parse(r.stage_started) : 0;
  const remaining = Math.max(0, total - done);
  const eta = done && stageMs >= 3000 && remaining ? (stageMs * remaining) / done : null;
  return (
    <div className="ab-run">
      <div className="ab-line">
        <span className={'ab-pill ' + r.status}>{pretty(r.status)}</span>
        <small>{when(r.finished || r.started)}</small>
      </div>
      <b>{r.stage || 'Ready for a refresh'}</b>
      {r.save_warning && <small role="alert">{r.save_warning}</small>}
      {r.failure_reason && <small role="alert">{r.failure_reason}</small>}
      {!!r.issues?.length && <Issues key={r.started} items={r.issues} />}
      {!!r.failed_pages && !r.issues?.some((item) => item.kind === 'Page') && (
        <small>Individual page errors were not recorded for this run.</small>
      )}
      {r.started && (
        <div className="ab-clock">
          <span>
            {active ? 'Elapsed' : 'Duration'} <b>{duration(elapsed)}</b>
          </span>
          {active && (
            <span>
              {eta
                ? 'Stage remaining ~' + duration(eta)
                : total && done >= total
                  ? 'Finishing stage'
                  : 'Estimating…'}
            </span>
          )}
        </div>
      )}
      {active && r.crawl_failed && (
        <small role="alert">{r.crawl_error || 'Live crawl failed.'} Checking saved sources only.</small>
      )}
      {active && (
        <>
          {total > 0 && (
            <div className="ab-line">
              <small>
                {fmt(done)} / {fmt(total)} {unit}
              </small>
              <strong>{Math.min(100, Math.floor((100 * done) / total))}%</strong>
            </div>
          )}
          <progress aria-label={r.stage} max={total || 1} value={total ? done : undefined} />
          {total > 0 && <small>{fmt(remaining)} left in this stage</small>}
        </>
      )}
      {r.pages != null && (
        <small>
          {fmt(r.pages)} eligible pages · {fmt(r.queued)} queued · {fmt(r.new_pages)} new URLs
        </small>
      )}
      {r.extract_total != null && (!active || r.stage !== 'Extracting documents') && (
        <small>
          {fmt(r.extract_done)} / {fmt(r.extract_total)} PDFs extracted
        </small>
      )}
      {r.pdf_checked != null && <small>{fmt(r.pdf_checked)} PDFs checked for updates</small>}
      {r.added != null && (
        <div className="ab-counts">
          {[
            ['New', r.added],
            ['Modified', r.modified],
            ['Repairs', r.repairs],
            ['Removed', r.removed],
          ].map(([label, value]) => (
            <span key={label}>
              <b>{fmt(Number(value))}</b>
              {label}
            </span>
          ))}
        </div>
      )}
      {r.changed != null && (
        <small>
          {fmt(r.changed)} records needing updates · {fmt(r.unchanged)} unchanged
        </small>
      )}
      {r.stats && (
        <small>
          {fmt(r.stats.child_chunks_upserted)} vectors written · {fmt(r.stats.stale_points_deleted)} deleted
        </small>
      )}
      {r.generated != null && (
        <small>
          {fmt(r.generated)} embeddings generated · {fmt(r.reused || 0)} resumed
        </small>
      )}
      {r.total != null && (!active || r.stage !== 'Embedding changes') && (
        <small>
          {fmt(r.done)} / {fmt(r.total)} vectors prepared
        </small>
      )}
      {!!(r.failed_pages || r.pdf_failed || r.missing_pages) && (
        <small className="ab-warn">
          {r.failed_pages || 0} page failures · {r.pdf_failed || 0} PDF issues · {r.missing_pages || 0} absent
          from sitemap
        </small>
      )}
    </div>
  );
}

class StaffAccessError extends Error {}

export function Admin() {
  const [session, setSession] = useState<{ csrf: string; expiresAt: number }>(),
    [data, setData] = useState<Board>(),
    [health, setHealth] = useState<ServiceHealth>(),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false);
  const [view, setView] = useState('Overview'),
    [filter, setFilter] = useState('all'),
    [query, setQuery] = useState('');
  const [issue, setIssue] = useState<Ticket>(),
    [modal, setModal] = useState(''),
    [offline, setOffline] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null),
    sequence = useRef(0);
  const [last, setLast] = useState('');
  function lock(message = '') {
    sequence.current++;
    setSession(undefined);
    setData(undefined);
    setHealth(undefined);
    setIssue(undefined);
    setModal('');
    setError(message);
    setOffline(false);
    setLast('');
    setView('Overview');
    setQuery('');
    setFilter('all');
    setBusy(false);
  }
  async function signOut() {
    if (!session) return;
    const csrf = session.csrf;
    lock();
    setBusy(true);
    try {
      await api(csrf, 'session', 'DELETE');
    } catch {
      setError('Dashboard locked. Could not confirm server sign-out.');
    } finally {
      setBusy(false);
    }
  }
  async function api(csrf: string, path: string, method = 'GET', body?: unknown) {
    const response = await fetch('/api/admin/' + path, {
      method,
      headers: { 'X-CSRF-Token': csrf, 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      redirect: 'error',
      cache: 'no-store',
      body: body ? JSON.stringify(body) : undefined,
      signal: AbortSignal.timeout(method === 'GET' ? 12000 : 60000),
    });
    const result = await response.json().catch(() => null);
    if (response.status === 401 || response.status === 403) {
      throw new StaffAccessError('Staff session ended. Sign in again.');
    }
    if (!response.ok || !result)
      throw new Error(
        typeof result?.detail === 'string'
          ? result.detail
          : 'Could not complete the request. Check the server.',
      );
    return result;
  }
  async function signIn(form: HTMLFormElement) {
    const input = form.elements.namedItem('key') as HTMLInputElement;
    setBusy(true);
    setError('');
    try {
      const pending = fetch('/api/admin/session', {
        method: 'POST', credentials: 'same-origin', redirect: 'error', cache: 'no-store',
        headers: { Authorization: 'Bearer ' + input.value.trim() },
        signal: AbortSignal.timeout(12000),
      });
      input.value = '';
      const response = await pending;
      const result = await response.json();
      if (!response.ok || !result.csrf || !result.expiresIn)
        throw new Error(result.detail || 'Could not sign in.');
      setSession({csrf: result.csrf, expiresAt: Date.now() + result.expiresIn * 1000});
      await load(result.csrf);
    } catch (e) {
      lock((e as Error).message);
    } finally {
      input.value = '';
      setBusy(false);
    }
  }
  async function load(csrf: string) {
    const id = ++sequence.current;
    try {
      const board = await api(csrf, 'board');
      if (sequence.current !== id) return;
      setData(board);
      setHealth(board.health);
      setOffline(false);
      setLast(new Date().toLocaleTimeString('en-IN'));
    } catch (e) {
      if (sequence.current === id) {
        if (e instanceof StaffAccessError) return lock(e.message);
        setOffline(true);
        try {
          const report = await api(csrf, 'health');
          if (sequence.current === id) setHealth(report);
        } catch (probeError) {
          if (sequence.current !== id) return;
          if (probeError instanceof StaffAccessError) return lock(probeError.message);
          setHealth(undefined);
        }
      }
    }
  }
  useEffect(() => {
    if (!session) return;
    const expiry = setTimeout(() => lock('Staff session expired. Sign in again.'),
      Math.max(0, session.expiresAt - Date.now()));
    const { csrf, expiresAt } = session;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      if (!document.hidden && !busy && Date.now() < expiresAt) await load(csrf);
      if (active) timer = setTimeout(poll, 5000);
    }
    timer = setTimeout(poll, 5000);
    return () => { active = false; clearTimeout(expiry); clearTimeout(timer); };
  }, [session, busy]);
  useEffect(() => {
    if (modal) dialog.current?.showModal();
    else dialog.current?.close();
  }, [modal]);
  function open(name: string) {
    setError('');
    setModal(name);
  }
  async function act(path: string, method: string, body?: unknown) {
    if (busy || !session) return;
    const id = ++sequence.current;
    setBusy(true);
    setError('');
    try {
      await api(session.csrf, path, method, body);
      if (id !== sequence.current) return;
      setModal('');
      setIssue(undefined);
      await load(session.csrf);
    } catch (e) {
      if (id !== sequence.current) return;
      if (e instanceof StaffAccessError) lock(e.message);
      else setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  if (!data && session && offline)
    return (
      <main className="ab ab-login">
        <section>
          <Brand />
          <p>Dashboard unavailable. Reconnecting…</p>
          <ServiceNotice health={health} />
          <button className="ab-secondary" onClick={signOut}>Sign out</button>
        </section>
      </main>
    );
  if (!data)
    return (
      <main className="ab ab-login">
        <section>
          <Brand />
          <div className="ab-art" aria-hidden>
            <div>
              <Icon name="db" />
            </div>
            <i>
              <Icon name="check" />
            </i>
            <i>
              <Icon name="ticket" />
            </i>
            <i>
              <Icon name="chat" />
            </i>
          </div>
          <h1>Staff workspace</h1>
          <p>Manage support tickets and keep the knowledge base up to date.</p>
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              await signIn(e.currentTarget);
            }}
          >
            <label>
              Staff access key
              <input
                type="password"
                autoComplete="current-password"
                required
                name="key"
                placeholder="Enter access key"
              />
            </label>
            {error && <p role="alert">{error}</p>}
            <button className="ab-primary" disabled={busy}>
              {busy ? 'Connecting…' : 'Open dashboard'}
              <Icon name="arrow" />
            </button>
          </form>
          <a href="/">Return to chatbot</a>
        </section>
      </main>
    );
  const { clusters, refresh: r, metrics: m } = data,
    running = r.status === 'running';
  const tickets = clusters.reduce((s, c) => s + c.ticket_count, 0);
  const closed = clusters
    .filter((c) => ['resolved', 'promoted_to_kb'].includes(c.status))
    .reduce((s, c) => s + c.ticket_count, 0);
  const shown = clusters
    .filter(
      (c) =>
        (filter === 'all' || filter === c.status) &&
        [c.canonical_title, c.category, c.cluster_id, c.issue_summary]
          .join(' ')
          .toLowerCase()
          .includes(query.toLowerCase()),
    )
    .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
  const overview = view === 'Overview';
  const list = (
    <section className="ab-card ab-tickets">
      <div className="ab-line">
        <h2>
          Ticket groups <small>{clusters.length}</small>
        </h2>
        {overview && (
          <button onClick={() => setView('Tickets')}>
            View all <Icon name="arrow" />
          </button>
        )}
      </div>
      <div className="ab-tools">
        <input
          type="search"
          aria-label="Search tickets"
          placeholder="Search issues or IDs"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <select value={filter} aria-label="Status" onChange={(e) => setFilter(e.target.value)}>
          <option value="all">All statuses</option>
          {Object.entries(labels).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </select>
      </div>
      <div className="ab-row ab-cols">
        <span>Issue</span>
        <span>Tickets</span>
        <span>Status</span>
        <span>Updated</span>
      </div>
      {shown.slice(0, overview ? 6 : undefined).map((c) => (
        <button
          className="ab-row"
          key={c.cluster_id}
          onClick={() => {
            setIssue(c);
            open('Review issue');
          }}
        >
          <span>
            <strong>{c.canonical_title}</strong>
            <small>{pretty(c.category)}</small>
          </span>
          <span>{c.ticket_count}</span>
          <span className={'ab-pill ' + c.status}>{labels[c.status]}</span>
          <small>{when(c.updated_at)}</small>
          <Icon name="arrow" />
        </button>
      ))}
      {!shown.length && (
        <div className="ab-empty">
          <Icon name="ticket" />
          <h3>{clusters.length ? 'No matching issues' : 'No tickets yet'}</h3>
          <p>
            {clusters.length
              ? 'Change your filters to see more tickets.'
              : 'Customer escalations will appear here automatically.'}
          </p>
        </div>
      )}
    </section>
  );
  const knowledge = (
    <section className="ab-card ab-knowledge">
      <div className="ab-line">
        <h2>Knowledge base</h2>
        <Icon name="db" />
      </div>
      <div className="ab-numbers">
        <span>
          <b>{fmt(data.vectors)}</b>Vectors
        </span>
        <span>
          <b>{fmt(data.records)}</b>Source records
        </span>
      </div>
      <Activity run={r} />
      <div className="ab-line">
        <small>Last index change</small>
        <b>{when(data.indexed)}</b>
      </div>
      <div className="ab-line">
        <small>Last successful refresh</small>
        <b>{r.last_success ? when(r.last_success) : 'No runs yet'}</b>
      </div>
      <div className="ab-line">
        <small>Daily refresh</small>
        <button className="ab-link" disabled={busy || running} onClick={() => open('Daily refresh')}>
          {r.daily ? 'Enabled' : 'Off'} <Icon name="arrow" />
        </button>
      </div>
      {r.daily && r.due && <small>Next check {when(r.due * 1000)}</small>}
      {overview && (
        <button className="ab-secondary" onClick={() => setView('Knowledge')}>
          Refresh history <Icon name="arrow" />
        </button>
      )}
    </section>
  );
  return (
    <main className="ab">
      <header>
        <div className="ab-wrap">
          <Brand />
          <nav>
            {['Overview', 'Tickets', 'Knowledge'].map((v, i) => (
              <button key={v} aria-current={view === v ? 'page' : undefined} onClick={() => setView(v)}>
                <Icon name={(['grid', 'ticket', 'db'] as const)[i]} />
                {v}
              </button>
            ))}
          </nav>
          <button disabled={busy} onClick={signOut}>
            <Icon name="exit" />
            Sign out
          </button>
        </div>
      </header>
      <div className="ab-wrap ab-body">
        <div className="ab-line ab-heading">
          <div>
            <h1>
              {overview ? 'Operations overview' : view === 'Knowledge' ? 'Knowledge base' : 'Support tickets'}
            </h1>
            <small>
              <span className={'ab-live ' + (offline ? 'ab-warn' : '')}>
                {offline ? 'Disconnected' : 'Live'}
              </span>{' '}
              Updated {last} · Every 5 seconds
            </small>
          </div>
          <button
            className="ab-primary"
            disabled={offline || running || busy || data.vectors == null}
            onClick={() => open('Refresh embeddings')}
          >
            <Icon name="refresh" />
            {running ? 'Refresh running…' : 'Refresh embeddings'}
          </button>
        </div>
        {offline && <p role="alert">Showing the last available data. Reconnecting…</p>}
        <ServiceNotice health={health} />
        {overview && <ProviderUsage budgets={data.budgets} />}
        {data.vectors == null && <p role="alert">Vector storage is unavailable.</p>}
        {overview && (
          <div className="ab-metrics">
            {(
              [
                ['chat', 'Chat requests', fmt(m.total_queries)],
                ['ticket', 'Active tickets', fmt(tickets - closed)],
                ['check', 'Resolved tickets', fmt(closed)],
                [
                  'clock',
                  'Average response',
                  m.total_queries ? (m.avg_latency_ms / 1000).toFixed(2) + ' s' : '—',
                ],
              ] as const
            ).map(([icon, title, value]) => (
              <section className="ab-card" key={title}>
                <span>
                  <Icon name={icon} />
                </span>
                <div>
                  <small>{title}</small>
                  <b>{value}</b>
                </div>
              </section>
            ))}
          </div>
        )}
        {view === 'Tickets' ? (
          list
        ) : (
          <div className="ab-layout">
            <div>
              {overview ? (
                list
              ) : (
                <section className="ab-card ab-history">
                  <h2>Refresh history</h2>
                  <p>{data.collection} · Last 10 runs</p>
                  {!r.history.length && (
                    <div className="ab-empty">
                      <Icon name="refresh" />
                      <h3>No completed refreshes</h3>
                      <p>The first run will appear here when it finishes.</p>
                    </div>
                  )}
                  {r.history.map((item) => (
                    <div key={item.started}>
                      <h3>
                        {item.source} · {when(item.started)}
                      </h3>
                      <Activity run={item} />
                    </div>
                  ))}
                </section>
              )}
              {overview && (
                <section className="ab-card ab-quality">
                  <h2>Chat performance</h2>
                  <div className="ab-line">
                    {[
                      ['Cache hits', m.cache_hit_rate_pct + '%'],
                      ['Web fallback', m.web_fallback_rate_pct + '%'],
                      ['Guardrail blocks', fmt(m.guardrail_blocks)],
                      ['Median latency', m.total_queries && m.median_latency_ms != null ? (m.median_latency_ms / 1000).toFixed(2) + ' s' : '—'],
                      ['P95 latency', m.total_queries ? (m.p95_latency_ms / 1000).toFixed(2) + ' s' : '—'],
                    ].map(([title, value]) => (
                      <div key={title}>
                        <small>{title}</small>
                        <b>{value}</b>
                      </div>
                    ))}
                  </div>
                  <p className="ab-latency-note">
                    {m.total_queries
                      ? <>Based on all {fmt(m.total_queries)} recorded chat requests. 95% took at most the P95 time.
                        {m.total_queries < 20 && ' With fewer than 20 requests, P95 is the slowest response.'}</>
                      : 'Latency will appear after the first chat request.'}
                  </p>
                </section>
              )}
            </div>
            <div>
              {knowledge}
              {!overview && (
                <section className="ab-card">
                  <h2>How refresh works</h2>
                  <p>
                    Checks the sitemap and eligible PDFs, compares content, and fills missing vectors.
                    Verified copies stay in place when a fetch fails.
                  </p>
                  <p>
                    The scheduler runs while the backend is online. The next check resumes after restart if
                    overdue.
                  </p>
                </section>
              )}
            </div>
          </div>
        )}
      </div>
      <dialog
        ref={dialog}
        aria-labelledby="ab-title"
        onCancel={(e) => {
          e.preventDefault();
          if (!busy) setModal('');
        }}
      >
        <div className="ab-line">
          <h2 id="ab-title">{modal}</h2>
          <button aria-label="Close" disabled={busy} onClick={() => setModal('')}>
            <Icon name="close" />
          </button>
        </div>
        {modal === 'Refresh embeddings' && (
          <>
            <p>
              Check AU pages and selected PDFs for changes. Only changed or missing content needs embeddings.
              A browser may open on the server. Leave it open and complete any AU verification within two
              minutes. You can close this dashboard while the job runs.
            </p>
            <button disabled={busy} className="ab-primary" onClick={() => act('refresh', 'POST')}>
              Start refresh
            </button>
          </>
        )}
        {modal === 'Daily refresh' && (
          <>
            <p>
              {r.daily
                ? 'Turn off automatic checks? Manual refresh stays available.'
                : 'Check for updates every 24 hours while the server is running. The first scheduled check is tomorrow.'}
            </p>
            <button
              disabled={busy}
              className="ab-primary"
              onClick={() => act('schedule', 'PUT', { enabled: !r.daily })}
            >
              {r.daily ? 'Disable' : 'Enable'} daily refresh
            </button>
          </>
        )}
        {modal === 'Review issue' && issue && (
          <>
            <p>
              <span className={'ab-pill ' + issue.status}>{labels[issue.status]}</span> · {issue.ticket_count}{' '}
              tickets
            </p>
            <h3>{issue.canonical_title}</h3>
            <small>
              {issue.cluster_id} · {pretty(issue.category)}
            </small>
            {issue.issue_summary !== issue.canonical_title && <p>{issue.issue_summary}</p>}
            {issue.staff_resolution && (
              <>
                <h3>{issue.status === 'promoted_to_kb' ? 'Published answer' : 'Resolution'}</h3>
                <p>{issue.staff_resolution}</p>
              </>
            )}
            {issue.status !== 'promoted_to_kb' && (
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  const fields = new FormData(e.currentTarget);
                  const status = (e.nativeEvent as SubmitEvent).submitter?.getAttribute('value');
                  if (status)
                    void act('clusters/' + encodeURIComponent(issue.cluster_id) + '/status', 'PATCH', {
                      status,
                      updated_at: issue.updated_at,
                      resolution: fields.get('note') || '',
                    });
                }}
              >
                {issue.status !== 'resolved' && (
                  <label>
                    Resolution note
                    <textarea
                      name="note"
                      required
                      maxLength={2000}
                      placeholder="Describe the fix without personal details."
                    />
                  </label>
                )}
                <div className="ab-line">
                  {issue.status === 'open' ? (
                    <button className="ab-secondary" formNoValidate disabled={busy} value="in_progress">
                      Start work
                    </button>
                  ) : (
                    <button className="ab-secondary" formNoValidate disabled={busy} value="open">
                      Reopen
                    </button>
                  )}
                  {issue.status === 'resolved' ? (
                    <button
                      type="button"
                      className="ab-primary"
                      disabled={busy}
                      onClick={() => open('Publish resolution')}
                    >
                      Review for publication
                    </button>
                  ) : (
                    <button disabled={busy} value="resolved" className="ab-primary">
                      Mark resolved
                    </button>
                  )}
                </div>
              </form>
            )}
          </>
        )}
        {modal === 'Publish resolution' && issue && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void act('promote-kb', 'POST', {
                cluster_id: issue.cluster_id,
                ...Object.fromEntries(new FormData(e.currentTarget)),
              });
            }}
          >
            <p>Only enter verified public guidance. The chatbot can use this answer immediately.</p>
            <label>
              Public title
              <input name="approved_title" maxLength={160} required />
            </label>
            <label>
              Approved answer
              <textarea name="approved_answer" maxLength={1800} required />
            </label>
            <label>
              Official AU source
              <input type="url" name="reference_url" placeholder="https://www.au.bank.in/…" required />
            </label>
            <label className="ab-confirm">
              <input type="checkbox" required />I verified the source and removed private details.
            </label>
            <button className="ab-primary" disabled={busy}>
              Publish to knowledge base
            </button>
          </form>
        )}
        {error && <p role="alert">{error}</p>}
      </dialog>
    </main>
  );
}
