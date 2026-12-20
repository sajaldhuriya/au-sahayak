import type {Language, Turn, TurnInput} from '../session/types';

const prefix = '/v1/chat/sessions';
const jsonHeaders = {'Content-Type': 'application/json'};

export type Session = {id: string; csrf: string; language: Language; pageKey: string; expiresAt: string};
type SessionPayload = {id: string; language: Language; pageContext: {pageKey: string}; expiresAt: string};

export class ChatApiError extends Error {
  constructor(readonly status: number, readonly code: string, readonly retryAfter = 0) { super(code); }
}

async function request<T>(url: string, options?: RequestInit) {
  let response: Response;
  try {
    response = await fetch(url, {...options, credentials: 'include', signal: AbortSignal.timeout(15000)});
  } catch {
    throw new ChatApiError(0, 'connection_error');
  }
  if (!response.ok) {
    const problem = await response.json().catch(() => ({})) as {code?: string};
    throw new ChatApiError(response.status, problem.code ?? 'request_failed', Number(response.headers.get('Retry-After')));
  }
  if (response.status === 204) return {data: undefined as T, headers: response.headers};
  return {data: await response.json() as T, headers: response.headers};
}

const path = (id: string) => prefix + '/' + encodeURIComponent(id);
const turnPath = (sessionId: string, turnId: string) => path(sessionId) + '/turns/' + encodeURIComponent(turnId);

function sessionOf(data: SessionPayload, headers: Headers, previousCsrf?: string): Session {
  const csrf = headers.get('X-CSRF-Token') ?? previousCsrf;
  if (!csrf) throw new ChatApiError(500, 'invalid_session');
  return {id: data.id, pageKey: data.pageContext.pageKey, language: data.language, expiresAt: data.expiresAt, csrf};
}

export async function createSession(pageKey: string, language: Language) {
  const {data, headers} = await request<SessionPayload>(prefix, {
    method: 'POST', headers: jsonHeaders, body: JSON.stringify({language, pageContext: {pageKey}}),
  });
  return sessionOf(data, headers);
}

export async function restoreSession(id: string) {
  const {data, headers} = await request<SessionPayload>(path(id));
  return sessionOf(data, headers);
}

export async function synchronize(session: Session, pageKey: string, language: Language) {
  if (session.pageKey === pageKey && session.language === language) return session;
  const {data, headers} = await request<SessionPayload>(path(session.id), {
    method: 'PATCH', headers: {...jsonHeaders, 'X-CSRF-Token': session.csrf},
    body: JSON.stringify({language, pageContext: {pageKey}}),
  });
  return sessionOf(data, headers, session.csrf);
}

export async function clearSession(session: Session) {
  await request<void>(path(session.id), {method: 'DELETE', headers: {'X-CSRF-Token': session.csrf}});
}

export async function listTurns(session: Session) {
  const turns: Turn[] = [];
  let cursor: string | undefined;
  do {
    const params = new URLSearchParams({limit: '50'});
    if (cursor) params.set('cursor', cursor);
    const {data} = await request<{items: Turn[]; nextCursor?: string}>(path(session.id) + '/turns?' + params);
    turns.push(...data.items);
    if (data.nextCursor && data.nextCursor === cursor) throw new ChatApiError(502, 'invalid_turn_page');
    cursor = data.nextCursor;
  } while (cursor);
  return turns.reverse();
}

function retryDelay(headers: Headers) {
  const header = headers.get('Retry-After');
  if (!header) return 750;
  const seconds = Number(header);
  const delay = Number.isFinite(seconds) ? seconds * 1000 : Date.parse(header) - Date.now();
  return Number.isFinite(delay) ? Math.min(10000, Math.max(250, delay)) : 750;
}

export async function recordPaint(session: Session, turnId: string, firstVisibleMs: number) {
  await request<void>(turnPath(session.id, turnId) + '/paint', {
    method: 'POST', headers: {...jsonHeaders, 'X-CSRF-Token': session.csrf},
    body: JSON.stringify({firstVisibleMs}),
  });
}

export async function cancelTurn(session: Session, turnId: string) {
  return (await request<Turn>(turnPath(session.id, turnId) + '/cancel', {
    method: 'POST', headers: {'X-CSRF-Token': session.csrf},
  })).data;
}

type Progress = (stage: string, verified?: string) => void;

function watchTurn(url: string, turn: Turn, update: (turn: Turn) => void, progress: Progress) {
  return new Promise<Turn | undefined>(resolve => {
    if (typeof EventSource === 'undefined') return resolve(undefined);
    const stream = new EventSource(url + '/events', {withCredentials: true});
    const timer = window.setTimeout(() => finish(), 90000);
    function finish(result?: Turn) {
      window.clearTimeout(timer);
      stream.close();
      resolve(result);
    }
    stream.onerror = () => finish();
    stream.onmessage = event => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.kind === 'progress') {
          update({...turn, question: msg.question, status: 'processing'});
          progress(msg.stage);
        } else if (msg.kind === 'verified') {
          progress('verified', msg.text);
        } else if (msg.kind === 'final' && msg.turn.id === turn.id) {
          finish(msg.turn);
        } else finish();
      } catch { finish(); }
    };
  });
}

export async function pollTurn(session: Session, turn: Turn, onUpdate: (turn: Turn) => void, wait = 0,
                               progress?: Progress) {
  const url = turnPath(session.id, turn.id);
  const deadline = Date.now() + 300000;
  if (progress && (turn.status === 'queued' || turn.status === 'processing')) {
    onUpdate(turn);
    const final = await watchTurn(url, turn, onUpdate, progress).catch(() => undefined);
    if (final) { onUpdate(final); return final; }
    progress('processing');
    wait = 0;
  }
  while (turn.status === 'queued' || turn.status === 'processing') {
    onUpdate(turn);
    if (Date.now() >= deadline) throw new ChatApiError(0, 'poll_timeout');
    if (wait) await new Promise(resolve => window.setTimeout(resolve, wait));
    const result = await request<Turn>(url);
    if (result.data.id !== turn.id) throw new ChatApiError(502, 'invalid_turn');
    turn = result.data;
    wait = retryDelay(result.headers);
  }
  onUpdate(turn);
  return turn;
}

export async function submitTurn(session: Session, pageKey: string, input: TurnInput, idempotencyKey: string,
                                 onUpdate: (turn: Turn) => void, replyToTurnId?: string, progress?: Progress) {
  const send = () => request<Turn>(path(session.id) + '/turns', {
    method: 'POST',
    headers: {...jsonHeaders, 'Idempotency-Key': idempotencyKey, 'X-CSRF-Token': session.csrf},
    body: JSON.stringify({input, pageContext: {pageKey}, replyToTurnId}),
  });
  const {data, headers} = await send().catch(async (err: unknown) => {
    // The admission middleware rejected this request before storing a turn.
    // Retry once using the same idempotency key. Never retry actions or quotas.
    if (input.type !== 'text' || !(err instanceof ChatApiError) || err.status !== 429 ||
        err.code !== 'capacity_busy' || !(err.retryAfter > 0 && err.retryAfter <= 5)) throw err;
    await new Promise(resolve => window.setTimeout(resolve, err.retryAfter * 1000));
    return send();
  });
  if (headers.get('Location') !== turnPath(session.id, data.id)) throw new ChatApiError(502, 'invalid_turn');
  return pollTurn(session, data, onUpdate, retryDelay(headers), progress);
}
