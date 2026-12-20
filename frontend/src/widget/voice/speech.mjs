export function segments(text, final = false) {
  const list = [];
  text = text.trimStart();
  while (text) {
    let cut = 0;
    for (const mark of text.matchAll(/[.!?।]+["”’)]?\s+|\n+/gu)) {
      const end = mark.index + mark[0].length;
      const phrase = text.slice(0, end).trim();
      // Keep numbered steps, titles and currency prefixes with the next words.
      if (
        /^(?:\d{1,3}|Mr|Mrs|Dr|Ms|Rs|No|e\.g|i\.e)\.$/i.test(phrase) ||
        /\b(?:Mr|Mrs|Dr|Ms|Rs|No|e\.g|i\.e)\.$/i.test(phrase)
      )
        continue;
      cut = end;
      break;
    }
    if (!cut && final) cut = text.length;
    if (text.length > 600 && (!cut || cut > 600))
      cut =
        text.lastIndexOf(" ", 600) > 0 ? text.lastIndexOf(" ", 600) + 1 : 600;
    if (!cut) break;
    const part = text.slice(0, cut).trim();
    if (
      /[\p{L}\p{N}]/u.test(
        part.replace(/https?:\/\/\S+|www\.\S+|\[\d+\]|【[^】]*】/gu, ""),
      )
    )
      list.push(part);
    text = text.slice(cut).trimStart();
  }
  return [list, text];
}
export const post = (path, text, signal, language) =>
  fetch(import.meta.env.VOICE_ORIGIN + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, language }),
    signal,
  });
export function speaker(status, fail, language) {
  const ctx = new AudioContext(),
    controller = new AbortController();
  ctx.resume().catch(() => { if (!controller.signal.aborted) { stop(); fail("Select Listen to allow audio."); } });
  const start = performance.now();
  let queue = Promise.resolve(),
    rest = "",
    until = 0,
    first = true,
    done = false,
    paused = false,
    pending = 0;
  const update = () => {
    if (controller.signal.aborted) return;
    if (done && !pending && ctx.currentTime >= until) {
      stop();
      return;
    }
    status(
      paused
        ? "Paused"
        : until > ctx.currentTime
          ? "Speaking"
          : "Preparing speech",
    );
  };
  function stop() {
    if (controller.signal.aborted) return;
    controller.abort();
    clearInterval(timer);
    ctx.close();
    status("");
  }
  const timer = setInterval(update, 150);
  function push(delta, final = false) {
    if (controller.signal.aborted) return;
    const [parts, left] = segments(rest + delta, final);
    rest = left;
    done = final;
    for (const text of parts) {
      pending++;
      queue = queue
        .then(async () => {
          if (controller.signal.aborted) return;
          const r = await post("/voice/synthesize", text, AbortSignal.any([controller.signal, AbortSignal.timeout(30000)]), language);
          if (!r.ok) throw Error();
          const buffer = await ctx.decodeAudioData(await r.arrayBuffer());
          if (controller.signal.aborted) return;
          const source = ctx.createBufferSource();
          source.buffer = buffer;
          source.connect(ctx.destination);
          until = Math.max(until, ctx.currentTime);
          source.start(until);
          until += buffer.duration + 0.09;
          if (first)
            console.info(
              "First audio ready (ms)",
              Math.round(performance.now() - start),
            );
          first = false;
          pending--;
          if (done && !pending)
            console.info(
              "All speech ready (ms)",
              Math.round(performance.now() - start),
            );
          update();
        })
        .catch(() => {
          if (!controller.signal.aborted) {
            stop();
            fail("Speech unavailable. You can still read the text.");
          }
        });
    }
    update();
  }
  return {
    push,
    stop,
    pause() {
      paused = !paused;
      (paused ? ctx.suspend() : ctx.resume()).catch(() => {
        if (!controller.signal.aborted) { stop(); fail("Cannot control playback."); }
      });
      update();
    },
  };
}
