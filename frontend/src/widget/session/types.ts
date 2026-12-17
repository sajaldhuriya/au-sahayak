export type Language = 'en' | 'hi' | 'hinglish';
export type SupportChoice = 'continue' | 'ticket';
export type TurnInput = {type: 'text'; text: string} | {type: 'support_choice'; choice: SupportChoice};
export type Citation = {id: string; title: string; sourceUrl: string; locator: string;
  excerpt?: string; pageMatch?: boolean; documents?: {url: string; label?: string; title?: string}[]};
export type TraceStep = {stage: string; elapsedMs: number; outcome: string; count?: number | null; searchQuery?: string | null};
export type Answer = {
  kind: 'conversation' | 'cited_answer' | 'clarification' | 'safe_fallback' | 'ticket_created';
  text: string;
  whyThisAnswer: {pageKey: string; pageLabel: string; intent: string; previousTurnId?: string};
  citations?: Citation[];
  actions?: ({id: string; label: string; type: 'open_url'; url: string} |
    {id: string; label: string; type: 'support_choice'; choice: SupportChoice})[];
  fallbackReason?: string;
  trace?: TraceStep[];
  cacheHit: boolean;
  latencyMs: number;
  metrics?: Record<string, number>;
  diagnosticTurnCount: number;
  ticket?: {cluster_id: string; status: string};
};

export type Turn = {
  firstVisibleMs?: number;
  id: string;
  question: string;
  createdAt: string;
  status: 'queued' | 'processing' | 'complete' | 'failed';
  answer?: Answer;
  failureCode?: string;
};
export type PageContext = {
  key: string;
  label: string;
  supportUrl: string;
  feesUrl: string;
  suggestions: {label: string; question: string; icon: string}[];
};

export function officialUrl(value?: string): string | undefined {
  if (!value) return;
  try {
    const url = new URL(value);
    if (url.protocol === 'https:' && !url.username && !url.password &&
        ['au.bank.in', 'aubank.in'].some(domain => url.hostname === domain || url.hostname.endsWith('.' + domain))) {
      return url.href;
    }
  } catch { /* Malformed source links are omitted. */ }
}
