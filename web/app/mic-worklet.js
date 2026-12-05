/* Mic-in AudioWorklet processor: getUserMedia -> Int16 PCM chunks
 * (s16le/48 kHz/mono), ~85 ms per chunk, ~96 kB/s upstream.
 *
 * Served as a real file rather than a blob: URL built at runtime: the
 * server's CSP is script-src 'self' (#117), and a blob: module counts as a
 * script, so addModule(blob:) is refused outright ("failed to load
 * worklet module script"). Loaded by app/shell.js via startMicIn(). */
class MicIn extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buf = new Int16Array(4096);
    this.n = 0;
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      const s = Math.max(-1, Math.min(1, ch[i]));
      this.buf[this.n++] = s < 0 ? s * 0x8000 : s * 0x7FFF;
      if (this.n === this.buf.length) {
        this.port.postMessage(this.buf.slice(0));
        this.n = 0;
      }
    }
    return true;
  }
}
registerProcessor('mic-in', MicIn);
