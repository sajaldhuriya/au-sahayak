class Capture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buf = new Int16Array(1600);
    this.i = 0;
    this.port.onmessage = ({data}) => {
      if (data === 'resume') { this.paused = false; return; }
      if (this.i) this.port.postMessage(this.buf.slice(0, this.i));
      this.i = 0;
      if (data === 'pause') { this.paused = true; return; }
      this.port.postMessage(null);
      this.done = true;
    };
  }
  process([input]) {
    if (this.done) return false;
    if (this.paused) return true;
    for (const v of input[0] || []) {
      this.buf[this.i++] = Math.round(Math.min(1, Math.max(-1, v)) * 32767);
      if (this.i === 1600) {
        this.port.postMessage(this.buf);
        this.i = 0;
      }
    }
    return true;
  }
}
registerProcessor("capture", Capture);
