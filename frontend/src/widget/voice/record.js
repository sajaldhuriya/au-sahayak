import { capture } from "./capture";
export async function record(canvas, lang, partial, ready, signal) {
  const chunks = [];
  let size = 0,
    id,
    ws,
    resolve,
    closed = false;
  signal.throwIfAborted();
  const result = new Promise((r) => (resolve = r));
  signal.addEventListener("abort", () => {
    if (id && ws?.readyState === 1) ws.send(JSON.stringify({type:"cancel",id}));
    ws?.close();
    resolve(null);
  }, {once:true});
  try {
    ws = new WebSocket(
      (import.meta.env.VOICE_ORIGIN || location.origin).replace(/^http/, "ws") + "/voice/stream",
    );
    ws.onopen = () => {
      ws.send(JSON.stringify({ type: "start", lang }));
      chunks.forEach((b) => ws.send(b));
    };
    ws.onmessage = (e) => {
      const m = JSON.parse(e.data);
      if (m.type === "started") {
        id = m.id;
        if (m.live === false) partial({ offline: true });
      }
      if (m.id !== id || (closed && m.type === "partial")) return;
      if (m.type === "partial")
        partial({
          language: m.language,
          confirmed: m.confirmed || "",
          draft: m.draft ?? m.text,
        });
      if (m.type === "final") resolve({ text: m.text, language: m.language });
      if (m.type === "error") resolve(null);
    };
    ws.onclose = () => {
      if (!closed) partial({ offline: true });
      resolve(null);
    };
  } catch {
    resolve(null);
  }
  let release;
  try {
    release = await capture(canvas, (b) => {
      if (size >= 1920000) return;
      b = b.slice(0, 1920000 - size);
      size += b.byteLength;
      chunks.push(b);
      if (ws?.readyState === 1) ws.send(b);
    }, signal);
  } catch (e) {
    ws?.close();
    throw e;
  }
  const finish = async (cancel) => {
    closed = true;
    await release();
    if (id && ws.readyState === 1)
      ws.send(JSON.stringify({ type: cancel ? "cancel" : "stop", id }));
    else resolve(null);
    if (cancel) {
      closed = true;
      ws?.close();
      return;
    }
    ready();
    const text = await Promise.race([
      result,
      new Promise((r) => setTimeout(() => r(null), 25000)),
    ]);
    closed = true;
    ws?.close();
    signal.throwIfAborted();
    if (text !== null) return text;
    const audio = new Blob(chunks);
    const parts = [];
    const languages = new Set();
    for (let pos = 0; pos < audio.size; pos += 960000) {
      const r = await fetch(import.meta.env.VOICE_ORIGIN + "/voice/transcribe?lang=" + lang, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: audio.slice(pos, pos + 960000),
        signal: AbortSignal.any([signal, AbortSignal.timeout(30000)]),
      });
      if (!r.ok)
        throw Error("Transcription unavailable. Type your message instead.");
      const batch = await r.json();
      parts.push(batch.text);
      if (batch.language) languages.add(batch.language);
    }
    return {
      text: parts.join(" ").trim(),
      language: languages.size > 1 ? "Hinglish" : [...languages][0],
    };
  };
  finish.setPaused = release.setPaused;
  return finish;
}
