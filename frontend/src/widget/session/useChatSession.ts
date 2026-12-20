import {useEffect, useRef, useState} from 'react';
import {cancelTurn, ChatApiError, clearSession, createSession, listTurns, pollTurn, recordPaint, restoreSession, submitTurn, synchronize} from '../clients/api';
import type {Session} from '../clients/api';
import type {Language, Turn, TurnInput} from './types';

const storageKey = 'au-sahayak-session';
const followUp = /^(?:and\b|aur\b|what about\b|how about\b|और|how many[?.! ]*$|(?:au )?(?:digital|value)(?: savings(?: account)?)?[?.! ]*$|(?:how (?:do|can|should) i|can i|where (?:do|can) i)\b.{0,90}\b(?:it|them|that)\b)/i;
type Issue = {text: string; retry?: () => void};

function expired(error: unknown): boolean {
  return error instanceof ChatApiError && [404, 410].includes(error.status);
}

function description(error: unknown): string {
  if (!(error instanceof ChatApiError) || [0, 502, 503, 504].includes(error.status)) {
    return 'Could not connect to AU Sahayak. Check the backend connection and try again.';
  }
  if (error.status === 429) {
    if (error.code === 'turn_limit') return 'This conversation reached its turn limit. Start a new conversation.';
    const reason = error.code === 'capacity_busy' ? 'The assistant is busy.' : 'Too many requests.';
    return reason + (error.retryAfter > 0 ? ' Try again in ' + error.retryAfter + ' seconds.' : ' Try again shortly.');
  }
  if (error.code === 'support_choice_unavailable') return 'That support choice has expired. Send a message to continue.';
  if (error.status === 409) return 'A previous question is still being processed. Try again shortly.';
  return 'The assistant could not complete this request.';
}

export function detectLanguage(text: string, last: Language): Language {
  if (/[\u0904-\u0939\u0958-\u0961]/u.test(text)) return /[a-z]/i.test(text) ? 'hinglish' : 'hi';
  if (/\b(mujhe|mera|meri|kaise|kya|chahiye|hai|hain|batao|bataiye|karna|khata|kitna|kitni|nahi|kahan|kaunsa|khulwana|kholna|aur|liye|ka|ki|ke|mein)\b/i.test(text)) return 'hinglish';
  return /[a-z]/i.test(text) ? 'en' : last;
}

export function speechLanguage(label: string | undefined, text: string): Language | undefined {
  switch (label?.toLowerCase()) {
    case 'hindi': case 'hi': return 'hi';
    case 'hinglish': case 'mixed': return 'hinglish';
    // The recognizer labels all Latin-script transcripts English, including Roman Hindi.
    case 'english': case 'en': return detectLanguage(text, 'en');
    default: return undefined;
  }
}

export function useChatSession(pageKey: string, open: boolean) {
  const session = useRef<Session | null>(null);
  const busy = useRef(false);
  const initialized = useRef(false);
  const [automatic, setAutomatic] = useState(() => sessionStorage.getItem('au-auto-language') === 'on');
  const [language, setLanguage] = useState<Language>('hinglish');
  const [turns, setTurns] = useState<Turn[]>([]);
  const [pending, setPending] = useState<string>();
  const [preview, setPreview] = useState('');
  const [stopping, setStopping] = useState(false);
  const activeTurn = useRef<string | undefined>(undefined);
  const timing = useRef<{start: number; id?: string} | undefined>(undefined);
  useEffect(() => {
    const sample = timing.current;
    const current = session.current;
    if (!sample || !current) return;
    if (!open || document.hidden) { timing.current = undefined; return; }
    const turn = turns.find(item => item.id === sample.id);
    if (!turn || (!turn.answer && !preview)) return;
    // Two animation frames approximate the first paint after React commits answer text.
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => {
        if (timing.current !== sample) return;
        timing.current = undefined;
        const ms = Math.round(performance.now() - sample.start);
        if (document.hidden || ms > 300000) return;
        setTurns(items => items.map(item => item.id === turn.id ? {...item, firstVisibleMs: ms} : item));
        void recordPaint(current, turn.id, ms).catch(() => undefined);
      });
    });
    return () => cancelAnimationFrame(frame);
  }, [turns, preview, open]);
  function progress(stage: string, verified?: string) {
    setPending(stage);
    if (verified) setPreview(text => text + verified);
  }

  async function stop() {
    const id = activeTurn.current;
    if (!session.current || !id || stopping) return;
    setStopping(true);
    try {
      await cancelTurn(session.current, id);
    } catch {
      if (activeTurn.current === id) {
        setStopping(false);
        setIssue({text: 'Could not stop this request. Please try again.'});
      }
    }
  }
  const [issue, setIssue] = useState<Issue>();

  function updateTurn(turn: Turn) {
    if (timing.current) timing.current.id = turn.id;
    if (turn.status === 'failed') timing.current = undefined;
    setTurns(previous => previous.some(item => item.id === turn.id)
      ? previous.map(item => item.id === turn.id
        ? {...turn, firstVisibleMs: turn.firstVisibleMs ?? item.firstVisibleMs} : item) : [...previous, turn]);
    if (turn.status === 'queued' || turn.status === 'processing') {
      activeTurn.current = turn.id;
      setPending(turn.status);
    } else {
      activeTurn.current = undefined;
      setPreview('');
    }
  }

  function forget() {
    timing.current = undefined;
    session.current = null;
    sessionStorage.removeItem(storageKey);
    setTurns([]);
  }

  async function attach(selected: Language) {
    const current = session.current;
    const next = current ? await synchronize(current, pageKey, selected) : await createSession(pageKey, selected);
    session.current = next;
    sessionStorage.setItem(storageKey, next.id);
    return next;
  }

  async function perform(action: () => Promise<void>, retry?: () => void) {
    if (busy.current) return;
    busy.current = true;
    setIssue(undefined);
    setPending('connecting');
    try {
      await action();
    } catch (error) {
      if (expired(error)) {
        forget();
        setIssue({text: 'This chat expired. Send a question to start a new conversation.'});
      } else {
        setIssue({text: description(error), retry});
      }
    } finally {
      activeTurn.current = undefined;
      setStopping(false);
      setPreview('');
      setPending(undefined);
      busy.current = false;
    }
  }

  function restore() {
    void perform(async () => {
      const saved = sessionStorage.getItem(storageKey);
      if (!saved) { await attach(language); return; }
      session.current = await restoreSession(saved);
      setLanguage(session.current.language);
      const restored = await listTurns(session.current);
      setTurns(restored);
      const active = restored.find(turn => turn.status === 'queued' || turn.status === 'processing');
      if (active) await pollTurn(session.current, active, updateTurn, 0, progress);
      await attach(session.current.language);
    }, restore);
  }

  useEffect(() => {
    if (!open || initialized.current) return;
    initialized.current = true;
    restore();
  }, [open]);

  function send(message: string | TurnInput, key = crypto.randomUUID(), previousId?: string, spoken?: Language) {
    const input = typeof message === 'string' ? {type: 'text' as const, text: message} : message;
    const previous = previousId ?? (input.type === 'text' && followUp.test(input.text)
      ? turns.findLast(turn => turn.status === 'complete' &&
          turn.answer?.whyThisAnswer.pageKey === pageKey &&
          turn.answer.whyThisAnswer.intent === 'faq_inquiry')?.id
      : undefined);
    void perform(async () => {
      timing.current = open && !document.hidden ? {start: performance.now()} : undefined;
      const selected = automatic && input.type === 'text'
        ? spoken ?? detectLanguage(input.text, language) : language;
      const current = await attach(selected);
      if (automatic) setLanguage(selected);
      const turn = await submitTurn(current, pageKey, input, key, updateTurn, previous, progress);
      if (turn.status === 'failed' && turn.failureCode !== 'cancelled') {
        setIssue({text: 'This turn failed. You can send the question again from the composer.'});
      }
    }, () => send(input, key, previous, spoken));
  }

  function changeLanguage(next: Language | 'auto') {
    setAutomatic(next === 'auto');
    sessionStorage.setItem('au-auto-language', next === 'auto' ? 'on' : 'off');
    if (next === 'auto') return;
    const prior = language;
    setLanguage(next);
    void perform(async () => {
      try { await attach(next); }
      catch (error) { setLanguage(prior); throw error; }
    }, () => changeLanguage(next));
  }

  function clear() {
    void perform(async () => {
      if (session.current) await clearSession(session.current);
      forget();
      await attach(language);
    }, clear);
  }

  return {automatic, language, turns, pending, issue, send, changeLanguage, clear, preview, stopping, stop,
    canStop: !!activeTurn.current && pending !== 'committing' && pending !== 'verified'};
}
