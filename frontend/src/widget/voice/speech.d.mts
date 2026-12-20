export function speaker(status: (status: string) => void, fail: (message: string) => void, language: string): {
  push(text: string, final: boolean): void;
  pause(): void;
  stop(): void;
};
