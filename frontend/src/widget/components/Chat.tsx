import {useEffect, useLayoutEffect, useRef, useState} from 'react';
import type {FormEvent, KeyboardEvent as ReactKeyboardEvent} from 'react';
import type {Citation, Language, PageContext, TraceStep} from '../session/types';
import {officialUrl} from '../session/types';
import {useChatSession} from '../session/useChatSession';
import {Icon} from './Icon';
import {SafeMarkdown} from './SafeMarkdown';
import {CitationDetails} from '../features/CitationDetails';

type Props = {page: PageContext; open: boolean; mobile: boolean; close: () => void; minimize: () => void;
  initialQuestion: string; launch: () => void};

const liveStages: Record<string, string> = {
  connecting: 'Connecting to AU Sahayak…', queued: 'Question queued…', processing: 'Working on your question…',
  safety: 'Checking privacy and safety…', understanding: 'Understanding your question…',
  retrieving: 'Searching AU Bank documents…', web: 'Checking the official AU website…',
  drafting: 'Preparing your answer…', verifying: 'Verifying claims against AU sources…',
  committing: 'Finishing up…', verified: 'Showing verified answer…',
};

const stageLabels: Record<string, string> = {
  request_policy: 'Request policy', cache: 'Semantic cache', input_guard: 'Input guard',
  classify_turn: 'Intent routing', conversation: 'Conversation reply', hybrid_search: 'Hybrid Qdrant search',
  rerank: 'Cross-encoder reranking', hydrate: 'SQLite source hydration', web_cache: 'Verified web cache', web_search: 'Web fallback',
  retrieve_and_sanitize: 'Retrieval and sanitization', grounded_answer: 'Grounded answer',
  no_evidence_triage: 'Evidence follow-up', diagnostic_question: 'Diagnostic question', escalate_ticket: 'Ticket clustering',
};

const outcomeLabels: Record<string, string> = {
  challenge: 'AU website requires browser verification', timeout: 'AU website timed out',
  browser_unavailable: 'Browser or sitemap unavailable', busy: 'Browser is busy',
  no_candidates: 'No matching AU pages', http_error: 'AU page unavailable',
  redirect: 'Redirect outside permitted pages', navigation: 'Could not open AU page',
  empty: 'No readable page content',
  groq: 'Groq', deepseek: 'DeepSeek', local_excerpt: 'Local excerpt', local_prompt: 'Local prompt', no_evidence: 'No verified evidence',
  local_rules: 'Local routing', classifier_fallback: 'Local fallback routing',
  official_catalog: 'Official AU sources',
};

function Trace({steps, metrics, visible}: {steps: TraceStep[]; metrics?: Record<string, number>; visible?: number}) {
  const [expanded, setExpanded] = useState(false);
  return <section className="trace">
    <button type="button" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>Workflow trace</button>
    {expanded && metrics && <div>
      <p><strong>Response timing</strong><br/>
        {visible != null && <>First visible answer ≈ {visible.toLocaleString()} ms<br/></>}
        Backend to answer {metrics.total_ms.toLocaleString()} ms<br/>
        {metrics.first_token_ms != null && <>First provider token {metrics.first_token_ms} ms<br/></>}
        Generation {metrics.generation_ms} ms · Review {metrics.review_ms} ms
      </p>
      <p><strong>{metrics.llm_calls} model calls</strong><br/>
        {metrics.input_tokens.toLocaleString()} input · {metrics.output_tokens.toLocaleString()} output<br/>
        {metrics.cached_tokens.toLocaleString()} cached input tokens
        {metrics.missing_usage > 0 && <><br/>Partial usage · {metrics.missing_usage} unreported</>}
      </p>
    </div>}
    {expanded && <ol>{steps.map((step, i) => <li key={i}><strong>{stageLabels[step.stage] ?? step.stage}</strong>
      <span>{outcomeLabels[step.outcome] ?? step.outcome} · {step.elapsedMs} ms
        {step.count == null ? '' : ' · ' + step.count + ' results'}</span>
      {step.searchQuery && <span style={{overflowWrap: 'anywhere'}}>
        <strong>{step.stage === 'retrieve_and_sanitize' ? 'Query sent to Qdrant'
          : ['deepseek', 'groq'].includes(step.outcome) ? 'LLM rewrite' : 'Local search candidate'}</strong>
        <br/><bdi>{step.searchQuery}</bdi>
      </span>}</li>)}</ol>}
  </section>;
}

const welcomeText = {
  en: 'Hello! How can I help?',
  hi: 'नमस्ते! मैं आपकी कैसे मदद कर सकता हूँ?',
  hinglish: 'Namaste! How can I help?',
};

export function Chat({page, open, close, minimize, initialQuestion, launch, mobile}: Props) {
  const {language, turns, pending, issue, send, changeLanguage, clear, stop, stopping, canStop, preview}
    = useChatSession(page.key, open);
  const [evidence, setEvidence] = useState<Citation>();
  const [message, setMessage] = useState('');
  const [debug, setDebug] = useState(() => new URLSearchParams(window.location.search).get('debug') === '1');
  const [copied, setCopied] = useState('');
  const panelRef = useRef<HTMLElement>(null);
  const launcherRef = useRef<HTMLButtonElement>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const sourceRef = useRef<HTMLHeadingElement>(null);
  const origin = useRef<{button: HTMLButtonElement; top: number} | null>(null);
  const latest = turns.at(-1);
  const phase = latest?.answer ? 'answer' : preview ? 'preview'
    : latest?.status === 'failed' ? 'failed' : latest?.question ? 'question' : 'waiting';
  const restoreFocus = useRef(false);

  useEffect(() => {
    if (open) {
      panelRef.current?.focus({preventScroll: true});
      restoreFocus.current = true;
    } else if (restoreFocus.current) launcherRef.current?.focus();
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const onEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented) close();
    };
    window.addEventListener('keydown', onEscape);
    return () => window.removeEventListener('keydown', onEscape);
  }, [open, close]);
  useEffect(() => {
    if (initialQuestion) setMessage(initialQuestion);
  }, [initialQuestion]);
  useLayoutEffect(() => {
    const body = logRef.current;
    if (!open || !body) return;
    if (evidence) {
      sourceRef.current?.focus({preventScroll: true});
      return;
    }
    if (origin.current?.button.isConnected) {
      body.scrollTop = origin.current.top;
      origin.current.button.focus({preventScroll: true});
      origin.current = null;
      return;
    }
    origin.current = null;
    if (!latest) return;
    // Only move for a new turn or answer, never for timing updates or more text.
    const target = body.querySelector<HTMLElement>(
      phase === 'answer' ? '.exchange:last-child .answer-author' :
      phase === 'preview' ? '[data-preview]' : '.exchange:last-child');
    if (target && phase !== 'waiting') {
      body.scrollTop += target.getBoundingClientRect().top - body.getBoundingClientRect().top - 12;
    } else {
      body.scrollTop = body.scrollHeight;
    }
  }, [latest?.id, phase, open, evidence]);

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (message.trim() && !pending) {
      origin.current = null;
      setEvidence(undefined);
      send(message.trim());
      setMessage('');
    }
  }

  function keepFocusInSheet(event: ReactKeyboardEvent<HTMLElement>) {
    if (!mobile || event.key !== 'Tab') return;
    const items = Array.from(event.currentTarget.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]), a[href], summary',
    )).filter(element => element.getClientRects().length);
    const first = items.at(0);
    const last = items.at(-1);
    const root = event.currentTarget.getRootNode() as Document | ShadowRoot;
    if (event.shiftKey && (root.activeElement === first || root.activeElement === panelRef.current)) {
      event.preventDefault();
      last?.focus();
    } else if (!event.shiftKey && root.activeElement === last) {
      event.preventDefault();
      first?.focus();
    }
  }

  if (!open) return <button ref={launcherRef} type="button" className="launcher" aria-expanded={false} onClick={launch}>
    <Icon name="ChatWhite"/> Ask AU सहायक
  </button>;

  return <>
    <div className="mobile-scrim" aria-hidden="true"/>
    <aside className="chat" ref={panelRef} tabIndex={-1} role={mobile ? 'dialog' : undefined}
      aria-modal={mobile || undefined} aria-label="AU Sahayak assistant" onKeyDown={keepFocusInSheet}>
      <header className="chat-header">
        <div className="identity">
          <span className="avatar"><Icon name="SparkOrangeInk"/></span>
          <div><strong>AU सहायक</strong><small>AU Bank assistant</small></div>
        </div>
        <label className="language">
          <span className="sr-only">Conversation language</span>
          <select value={language} disabled={!!pending} onChange={event => changeLanguage(event.target.value as Language)}>
            <option value="hinglish">Hinglish</option><option value="en">English</option><option value="hi">हिन्दी</option>
          </select>
          <Icon name="DownWhite"/>
        </label>
        <button className="icon-button close" aria-label="Minimize assistant" onClick={minimize}><Icon name="DownWhite"/></button>
        <button className="icon-button close" aria-label="Close assistant" onClick={close}><Icon name="XWhite"/></button>
      </header>
      <div className="page-context"><Icon name="LinkPlum"/> <span>Current page</span> <strong>{page.label}</strong>
        <button className="chat-tool" type="button" aria-pressed={debug} onClick={() => setDebug(value => !value)}>Trace</button>
        <button className="chat-tool" type="button" disabled={!!pending || !turns.length} onClick={() => {
          setEvidence(undefined);
          clear();
        }}>Clear</button>
      </div>
      {evidence && <div className="chat-body">
        <CitationDetails citation={evidence} headingRef={sourceRef} back={() => setEvidence(undefined)}/>
      </div>}
      <div className="chat-body" ref={logRef} hidden={!!evidence}>
          {!turns.length && <div className="welcome">
            <section className="welcome-card">
              <span className="avatar"><Icon name="SparkPlum"/></span>
              <h2>{welcomeText[language]}</h2>
              <p>Ask about {page.key === 'home' ? 'savings accounts or fees' : page.label}. I’ll point you to AU Bank’s official information.</p>
            </section>
            <p className="prompt-label">Popular questions</p>
            <div className="prompts">{page.suggestions.map(prompt => <button type="button" key={prompt.label} disabled={!!pending}
              onClick={() => send(prompt.question)}><Icon name={prompt.icon}/>{prompt.label}</button>)}</div>
            <a className="secure" href={page.supportUrl} target="_blank" rel="noopener noreferrer">
              <Icon name="ShieldMoss"/> Account-specific help <Icon name="DiagMoss"/>
            </a>
          </div>}
          <div role="log" aria-label="Conversation">
            {turns.map(turn => {
              const answer = turn.answer;
              const hasEvidence = answer?.kind === 'cited_answer' && !!answer.citations?.length;
              return <div className="exchange" key={turn.id}>
                {turn.question && <p className="bubble">{turn.question}</p>}
                {!answer && turn.status === 'failed' && <p className="chat-notice">
                  {turn.failureCode === 'cancelled' ? 'Response stopped.' : 'This turn could not be completed.'}</p>}
                {answer && <>
                  <div className="answer-author"><span className="avatar"><Icon name="SparkOrangeInk"/></span>AU सहायक</div>
                  <article className="response">
                    {answer.diagnosticTurnCount > 0 && answer.kind === 'clarification' && <p className="diagnostic">
                      Step {answer.diagnosticTurnCount} of 2 · {answer.diagnosticTurnCount === 1 ? 'Understanding the issue' : 'Troubleshooting'}
                    </p>}
                    {answer.ticket && <p className="diagnostic">Demo ticket logged · {answer.ticket.cluster_id}</p>}
                    <SafeMarkdown text={answer.text}/>
                    {answer.ticket && <p className="ticket-note">Logged in the hackathon dashboard. Official AU Bank support is available separately.</p>}
                    {hasEvidence && <details className="why sources">
                      <summary>Sources &amp; links ({answer.citations?.length})</summary>
                      {answer.citations?.some(citation => citation.pageMatch) &&
                        <div>Current page · {answer.whyThisAnswer.pageLabel}</div>}
                      {answer.whyThisAnswer.previousTurnId && <div>Used the previous question for context</div>}
                      {answer.citations?.map(citation => {
                        const url = officialUrl(citation.sourceUrl);
                        return <div className="source-row" key={citation.id}>
                          <button type="button" id={'source-' + citation.id} className="citation"
                            onClick={event => {
                              origin.current = {button: event.currentTarget, top: logRef.current?.scrollTop ?? 0};
                              setEvidence(citation);
                            }}>
                            <span><Icon name="BookPlum"/>{citation.title}</span>
                            <small>View evidence{citation.documents?.length ? ' & documents' : ''}</small>
                          </button>
                          {url && <a href={url} target="_blank" rel="noopener noreferrer"
                            aria-label={'Open official AU source in a new tab for ' + citation.title}>Open ↗</a>}
                        </div>;
                      })}
                    </details>}
                    <div className="response-tools">
                      <button type="button" className="chat-tool" onClick={() => {
                        void navigator.clipboard.writeText(answer.text).then(() => setCopied(turn.id), () => setCopied('failed'));
                      }}>{copied === turn.id ? 'Copied' : 'Copy'}</button>
                      {copied === 'failed' && <span role="status">Copy unavailable</span>}
                      {debug && <span>{answer.cacheHit ? 'Cache hit · ' : ''}{answer.latencyMs} ms</span>}
                      {debug && <time dateTime={turn.createdAt}>{new Date(turn.createdAt).toLocaleTimeString()}</time>}
                    </div>
                    {debug && (!!answer.trace?.length || answer.metrics) &&
                      <Trace steps={answer.trace ?? []} metrics={answer.metrics} visible={turn.firstVisibleMs}/>}
                  </article>
                  {!!answer.actions?.length && <div className="answer-actions">
                    {answer.actions.map(action => {
                      if (action.type === 'support_choice') {
                        return turns.at(-1)?.id === turn.id && <button type="button" className="choice"
                          key={action.id} disabled={!!pending}
                          onClick={() => send({type: 'support_choice', choice: action.choice}, undefined, turn.id)}>
                          {action.label}
                        </button>;
                      }
                      const url = officialUrl(action.url);
                      return url && <a className="secure" key={action.id} href={url} target="_blank" rel="noopener noreferrer">{action.label} ↗</a>;
                    })}
                  </div>}
                </>}
              </div>;
            })}
          </div>
        {preview && <article className="response" data-preview><SafeMarkdown text={preview}/></article>}
        {pending && <p className="chat-notice" role="status">
          {stopping ? 'Stopping…' : liveStages[pending] ?? liveStages.processing}
          {canStop && <button type="button" className="chat-tool" onClick={stop} disabled={stopping}
            aria-label="Stop response">■ Stop</button>}
        </p>}
        {issue && <div className="chat-notice" role="alert">{issue.text}{' '}
          {issue.retry && <button type="button" className="choice" onClick={issue.retry}>Try again</button>}
        </div>}
      </div>
      <footer className="chat-footer">
        <form className="composer" onSubmit={onSubmit}>
          <label className="sr-only" htmlFor="question">Ask a question</label>
          <input id="question" placeholder={turns.length ? 'Ask a follow-up…' : 'Type your question…'}
            value={message} readOnly={!!pending} maxLength={2000} onChange={event => setMessage(event.target.value)}/>
          <button type="submit" className="icon-button send" aria-label="Send question" disabled={!!pending || !message.trim()}>
            <Icon name="SendWhite"/>
          </button>
        </form>
        <p><Icon name="LockSlate"/> Keep OTPs, PINs and account numbers private.</p>
      </footer>
    </aside>
  </>;
}
