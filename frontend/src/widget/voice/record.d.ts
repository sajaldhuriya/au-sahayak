export type Draft = {confirmed?: string; draft?: string; language?: string; offline?: boolean};
export type Finish = ((cancel: boolean) => Promise<{text: string; language?: string} | undefined>) & {setPaused(value: boolean): void};
export function record(canvas: HTMLCanvasElement, lang: string, partial: (draft: Draft) => void,
  ready: () => void, signal: AbortSignal): Promise<Finish>;
