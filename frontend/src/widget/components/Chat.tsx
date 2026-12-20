import {useEffect, useLayoutEffect, useRef, useState} from 'react';
import type {FormEvent, KeyboardEvent as ReactKeyboardEvent} from 'react';
import type {Citation, Language, PageContext} from '../session/types';
import {officialUrl} from '../session/types';
import {useChatSession, speechLanguage} from '../session/useChatSession';
import {useVoice} from '../voice/Voice';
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

const welcomeText = {
  en: 'Hello! How can I help?',
  hi: 'नमस्ते! मैं आपकी कैसे मदद कर सकता हूँ?',
  hinglish: 'Namaste! How can I help?',
};

export function Chat({page, open, close, minimize, initialQuestion, launch, mobile}: Props) {
  const {language, automatic, turns, pending, issue, send, changeLanguage, clear, stop, stopping, canStop, preview}
    = useChatSession(page.key, open);
  const [evidence, setEvidence] = useState<Citation>();
  const [message, setMessage] = useState('');
  const [spoken, setSpoken] = useState<Language>();
  const detectedLabel = spoken && {hi: 'Hindi', en: 'English', hinglish: 'Hinglish'}[spoken];
  const [copied, setCopied] = useState('');
  const panelRef = useRef<HTMLElement>(null);
  const launcherRef = useRef<HTMLButtonElement>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const sourceRef = useRef<HTMLHeadingElement>(null);
  const origin = useRef<{button: HTMLButtonElement; top: number} | null>(null);
  const latest = turns.at(-1);
  const mode = automatic ? 'auto' : language;
  const voice = useVoice(open, !!pending, latest, mode, (text, detected) => {
    const next = speechLanguage(detected, text);
    setSpoken(previous => previous && next && previous !== next ? 'hinglish' : next);
    setMessage(previous => [previous.trimEnd(), text.trim()].filter(Boolean).join(' '));
  });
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
    if (initialQuestion) { setMessage(initialQuestion); setSpoken(undefined); }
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
    if (message.trim() && !pending && !voice.busy && message.length <= 2000) {
      origin.current = null;
      setEvidence(undefined);
      voice.submitting();
      send(message.trim(), undefined, undefined, spoken);
      setSpoken(undefined);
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
          <select value={mode} disabled={!!pending || voice.busy} onChange={event => {
            voice.reset();
            setSpoken(undefined);
            changeLanguage(event.target.value as Language | 'auto');
          }}>
            <option value="auto">Auto</option><option value="hinglish">Hinglish</option><option value="en">English</option><option value="hi">हिन्दी</option>
          </select>
          <Icon name="DownWhite"/>
        </label>
        <button className="icon-button close" aria-label="Minimize assistant" onClick={minimize}><Icon name="DownWhite"/></button>
        <button className="icon-button close" aria-label="Close assistant" onClick={close}><Icon name="XWhite"/></button>
      </header>
      <div className="page-context"><Icon name="LinkPlum"/> <span>Current page</span> <strong>{page.label}</strong>
        <button className="chat-tool" type="button" disabled={!!pending || !turns.length} onClick={() => {
          setEvidence(undefined);
          voice.reset();
          setSpoken(undefined);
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
              onClick={() => { voice.submitting(); send(prompt.question); }}><Icon name={prompt.icon}/>{prompt.label}</button>)}</div>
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
                      {voice.playback(turn.id, answer.text, answer.language)}
                      {copied === 'failed' && <span role="status">Copy unavailable</span>}
                    </div>
                  </article>
                  {!!answer.actions?.length && <div className="answer-actions">
                    {answer.actions.map(action => {
                      if (action.type === 'support_choice') {
                        return turns.at(-1)?.id === turn.id && <button type="button" className="choice"
                          key={action.id} disabled={!!pending}
                          onClick={() => { voice.submitting(); send({type: 'support_choice', choice: action.choice}, undefined, turn.id); }}>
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
        {voice.notice}
        {automatic && detectedLabel && !voice.busy && !voice.notice &&
          <div className="voice-note" role="status">Detected {detectedLabel}</div>}
        {message.length > 2000 && <div role="alert" className="voice-note">Shorten your message to 2,000 characters.</div>}
        <form className="composer" onSubmit={onSubmit}>
          {voice.controls}
          {!voice.busy && <>
          <label className="sr-only" htmlFor="question">Ask a question</label>
          <input id="question" placeholder={turns.length ? 'Ask a follow-up…' : 'Type your question…'}
            value={message} readOnly={!!pending} maxLength={2000} onChange={event => {
              voice.dismiss();
              const value = event.target.value;
              if (value.trim() !== message.trim()) setSpoken(undefined);
              setMessage(value);
            }}/>
          {voice.mic}
          <button type="submit" className="icon-button send" aria-label="Send question" disabled={!!pending || voice.busy || !message.trim() || message.length > 2000}>
            <Icon name="SendWhite"/>
          </button>
          </>}
        </form>
        <p><Icon name="LockSlate"/> Keep OTPs, PINs and account numbers private. {voice.toggle}</p>
      </footer>
    </aside>
  </>;
}
