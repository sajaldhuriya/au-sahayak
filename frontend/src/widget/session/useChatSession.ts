import {useEffect, useRef, useState} from 'react';
import {ChatApiError, clearSession, createSession, listTurns, pollTurn, restoreSession, submitTurn, synchronize} from '../clients/api';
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
  if (error.status === 429) return 'This conversation reached its turn limit. Start a new conversation.';
  if (error.code === 'support_choice_unavailable') return 'That support choice has expired. Send a message to continue.';
  if (error.status === 409) return 'A previous question is still being processed. Try again shortly.';
  return 'The assistant could not complete this request.';
}

export function useChatSession(pageKey: string, open: boolean) {
  const session = useRef<Session | null>(null);
  const busy = useRef(false);
  const initialized = useRef(false);
  const [language, setLanguage] = useState<Language>('hinglish');
  const [turns, setTurns] = useState<Turn[]>([]);
  const [pending, setPending] = useState<string>();
  const [issue, setIssue] = useState<Issue>();

  function updateTurn(turn: Turn) {
    setTurns(previous => previous.some(item => item.id === turn.id)
      ? previous.map(item => item.id === turn.id ? turn : item) : [...previous, turn]);
    if (turn.status === 'queued' || turn.status === 'processing') setPending(turn.status);
  }

  function forget() {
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
      if (active) await pollTurn(session.current, active, updateTurn);
      await attach(session.current.language);
    }, restore);
  }

  useEffect(() => {
    if (!open || initialized.current) return;
    initialized.current = true;
    restore();
  }, [open]);

  function send(message: string | TurnInput, key = crypto.randomUUID(), previousId?: string) {
    const input = typeof message === 'string' ? {type: 'text' as const, text: message} : message;
    const previous = previousId ?? (input.type === 'text' && followUp.test(input.text)
      ? turns.findLast(turn => turn.status === 'complete' &&
          turn.answer?.whyThisAnswer.pageKey === pageKey &&
          turn.answer.whyThisAnswer.intent === 'faq_inquiry')?.id
      : undefined);
    void perform(async () => {
      const current = await attach(language);
      const turn = await submitTurn(current, pageKey, input, key, updateTurn, previous);
      if (turn.status === 'failed') {
        setIssue({text: 'This turn failed. You can send the question again from the composer.'});
      }
    }, () => send(input, key, previous));
  }

  function changeLanguage(next: Language) {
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

  return {language, turns, pending, issue, send, changeLanguage, clear};
}
