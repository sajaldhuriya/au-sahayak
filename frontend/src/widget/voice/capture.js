import processor from './pcm.js?raw';

export async function capture(canvas, onData, signal) {
  if (!navigator.mediaDevices)
    throw Error("Use HTTPS or localhost for microphone access.");
  const ctx = new AudioContext({ sampleRate: 16000 });
  let paused = false;
  let stream, frame, node, finish;
  function release() {
    signal.removeEventListener("abort",release);
    cancelAnimationFrame(frame);
    stream?.getTracks().forEach((t) => t.stop());
    node?.disconnect();
    if (ctx.state !== "closed") void ctx.close();
  }
  signal.addEventListener("abort",release,{once:true});
  try {
    await ctx.resume();
    signal.throwIfAborted();
    // Prepare the processor before opening the microphone so the first words are captured.
    const url = URL.createObjectURL(new Blob([processor], {type:"text/javascript"}));
    let timeout;
    try {
      await Promise.race([ctx.audioWorklet.addModule(url), new Promise((_, reject) => {
        timeout = setTimeout(() => reject(Error("Audio worklet unavailable")), 1200);
      })]);
      node = new AudioWorkletNode(ctx, "capture");
      node.port.onmessage = ({data}) => data ? onData(data.buffer) : finish?.();
    } catch {
      signal.throwIfAborted();
      // Some browser profiles block AudioWorklet modules. Keep the same mono PCM contract.
      node = ctx.createScriptProcessor(2048, 1, 1);
      node.onaudioprocess = ({inputBuffer}) => {
        if (signal.aborted || paused) return;
        const pcm = Int16Array.from(inputBuffer.getChannelData(0),
          v => Math.round(Math.min(1, Math.max(-1, v)) * 32767));
        onData(pcm.buffer);
      };
    } finally {
      clearTimeout(timeout);
      URL.revokeObjectURL(url);
    }
    signal.throwIfAborted();
    stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    signal.throwIfAborted();
    const source = ctx.createMediaStreamSource(stream), meter = ctx.createAnalyser();
    meter.fftSize = 1024;
    source.connect(meter).connect(node).connect(ctx.destination);
    const samples = new Float32Array(meter.fftSize);
    const pen = canvas.getContext("2d");
    const history = new Float32Array(124);
    let level = 0,
      last = performance.now(),
      tick = last;
    function draw(now) {
      frame = requestAnimationFrame(draw);
      const dt = now - last;
      if (paused || dt < 30) return;
      last = now;
      meter.getFloatTimeDomainData(samples);
      let energy = 0;
      for (const sample of samples) energy += sample * sample;
      const rms = Math.sqrt(energy / samples.length);
      const target = Math.min(1, Math.sqrt(Math.max(0, rms - 0.004) * 7));
      level +=
        (target - level) * (1 - Math.exp(-dt / (target > level ? 85 : 250)));
      if (now - tick >= 95) {
        history.copyWithin(0, 1);
        history[history.length - 1] = level;
        tick = now;
      }
      if (canvas.hidden || !canvas.clientWidth) return;
      const width = canvas.clientWidth,
        height = canvas.clientHeight;
      const ratio = window.devicePixelRatio || 1;
      if (
        canvas.width !== Math.round(width * ratio) ||
        canvas.height !== Math.round(height * ratio)
      ) {
        canvas.width = Math.round(width * ratio);
        canvas.height = Math.round(height * ratio);
      }
      pen.setTransform(ratio, 0, 0, ratio, 0, 0);
      pen.clearRect(0, 0, width, height);
      pen.lineCap = "round";
      pen.lineWidth = 3.4;
      pen.strokeStyle = getComputedStyle(canvas).color;
      const count = Math.min(history.length - 1, Math.floor(width / 6));
      const spacing = width / count;
      const offset = Math.min(1, (now - tick) / 95);
      pen.beginPath();
      for (let i = 0; i <= count; i++) {
        const x = width - (i + offset) * spacing - 2;
        const value = history[history.length - 1 - i];
        const half = value * (height / 2 - 5);
        pen.moveTo(x, height / 2 - half);
        pen.lineTo(x, height / 2 + half + 0.1);
      }
      pen.stroke();
    }
    frame = requestAnimationFrame(draw);
    const stop = async () => {
      if (node.port) await new Promise((resolve) => {
        finish = resolve;
        node.port.postMessage("flush");
        setTimeout(resolve, 300);
      });
      release();
    };
    stop.setPaused = value => {
      paused = value;
      for (const track of stream.getAudioTracks()) track.enabled = !paused;
      node.port?.postMessage(paused ? "pause" : "resume");
      last = tick = performance.now();
    };
    return stop;
  } catch (e) {
    release();
    throw e;
  }
}
