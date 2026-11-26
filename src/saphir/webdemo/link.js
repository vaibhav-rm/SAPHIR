/* Real ggwave TX/RX link. API mirrors the official ggwave-js example:
 * ggwave_factory() -> getDefaultParameters -> init -> encode/decode.
 * TX pauses capture during transmission (official pattern).
 */
"use strict";

const GG = {
  ready: false, gg: null, inst: null, ctx: null,
  protocol: null, capturing: false, recorder: null, mediaStream: null,
  onText: null, // (text) => void, called for every decoded payload
  log: (...a) => console.log("[ggwave]", ...a),

  async init(ctx) {
    if (this.ready) return;
    this.ctx = ctx;
    const gg = await ggwave_factory();
    gg.disableLog();
    const params = gg.getDefaultParameters();
    params.sampleRateInp = ctx.sampleRate;
    params.sampleRateOut = ctx.sampleRate;
    this.inst = gg.init(params);
    this.gg = gg;
    // FASTEST: ~2x shorter airtime than FAST (4.7s -> 8.8s for a full 133B
    // burst, measured with this WASM build). Retry absorbs the robustness cost.
    this.protocol = gg.ProtocolId.GGWAVE_PROTOCOL_AUDIBLE_FASTEST;
    // TX bus with a tap for the wave canvas; mic gets its own tap (no feedback).
    // Bursts are peak-normalized in pcmFromEncoded, so the bus stays at unity.
    this.txBus = ctx.createGain(); this.txBus.gain.value = 1.0; // level set per burst
    this.txAn = ctx.createAnalyser(); this.txAn.fftSize = 2048;
    this.txBus.connect(this.txAn); this.txBus.connect(ctx.destination);
    this.micAn = ctx.createAnalyser(); this.micAn.fftSize = 2048;
    this._txUntil = 0; this._txColor = "#4ade80";
    this._peerUntil = 0; this._peerColor = "#4ade80";
    this.ready = true;
  },

  // Heard a decoded frame from peer f ('c' | 'r'): flash the wave in their color.
  flashPeer(f) {
    this._peerColor = f === "r" ? "#e0a030" : "#4ade80";
    this._peerUntil = performance.now() + 1500;
  },

  // ggwave returns the encoded burst as an Int8Array *view* of the WASM heap;
  // its sample format is F32 (getDefaultParameters().sampleFormatOut), so the
  // bytes are raw float32 PCM, not 8-bit amplitudes. Copy them out of the heap
  // (it is reused by the next encode) and normalize the peak for playback.
  // 0.9 rather than 0.5: phone speakers are quiet and the far device's mic
  // needs the level, while there is nothing else on the bus to clip.
  pcmFromEncoded(bytes, peak = 0.9) {
    const pcm = new Float32Array(bytes.buffer, bytes.byteOffset, bytes.byteLength / 4).slice();
    let max = 0;
    for (let i = 0; i < pcm.length; i++) max = Math.max(max, Math.abs(pcm[i]));
    if (max > 0) for (let i = 0; i < pcm.length; i++) pcm[i] *= peak / max;
    return pcm;
  },

  // Microphone samples are Float32, which is exactly what decode() expects
  // (sampleFormatInp is F32 too): hand over the raw bytes, do not rescale.
  bytesForDecode(samples) {
    return new Int8Array(samples.buffer, samples.byteOffset, samples.byteLength);
  },

  // Encode text -> real ggwave waveform -> play. Returns airtime ms.
  // listen=true keeps capture running so the probe can hear this device.
  async send(text, color, listen = false) {
    if (!this.ready) throw new Error("ggwave not initialized (click Start first)");
    if (text.length > 138) throw new Error(`payload ${text.length}B exceeds 138B ggwave budget`);
    this.setCapture(listen);
    const wav = this.gg.encode(this.inst, text, this.protocol, 10);
    const pcm = this.pcmFromEncoded(wav);
    const buf = this.ctx.createBuffer(1, pcm.length, this.ctx.sampleRate);
    buf.getChannelData(0).set(pcm);
    const src = this.ctx.createBufferSource();
    src.buffer = buf; src.connect(this.txBus);
    const ms = (pcm.length / this.ctx.sampleRate) * 1000;
    if (color) this._txColor = color;
    this._txUntil = performance.now() + ms;
    src.start();
    await new Promise((r) => { src.onended = r; setTimeout(r, ms + 400); });
    await new Promise((r) => setTimeout(r, 250)); // tail guard
    return ms;
  },

  // Gate decoding with a flag instead of disconnecting the recorder graph.
  // Disconnect/reconnect of a ScriptProcessor is unreliable on mobile Safari
  // and Chrome for Android: after the first TX the node can stop firing for
  // good, which leaves the receptionist permanently deaf. Keeping the graph
  // connected and skipping work while muted costs one early return per block.
  setCapture(on) {
    this.capturing = on;
    const dot = document.getElementById("micdot"), lab = document.getElementById("miclabel");
    if (dot) dot.className = "mdot " + (on ? "on" : "");
    if (lab) lab.textContent = on ? "mic live" : "mic off";
  },

  // Decode one 1024-sample block of microphone input. Shared by the worklet
  // and the ScriptProcessor fallback.
  _decodeBlock(samples) {
    if (!this.capturing) return null;
    const res = this.gg.decode(this.inst, this.bytesForDecode(samples));
    if (!res || !res.length) return null;
    try {
      const text = new TextDecoder("utf-8").decode(res);
      if (this.onText) this.onText(text);
      return text;
    } catch (_) {
      return null;
    }
  },

  async startMic() {
    const constraints = { audio: { echoCancellation: false, autoGainControl: false, noiseSuppression: false } };
    const stream = await navigator.mediaDevices.getUserMedia(constraints);
    this.mediaStream = this.ctx.createMediaStreamSource(stream);
    this.mediaStream.connect(this.micAn); // tap only — never routed to speakers
    this.silence = this.ctx.createGain(); this.silence.gain.value = 0;
    this.silence.connect(this.ctx.destination); // worklet needs a sink; muted

    // AudioWorklet over ScriptProcessor: a dropped block costs the whole burst
    // (measured: skip 1 block in 8 and no protocol decodes), and ScriptProcessor
    // runs on the main thread where phones drop blocks under UI/GC load.
    if (this.ctx.audioWorklet && this.ctx.audioWorklet.addModule) {
      try {
        await this._startWorklet();
        this.setCapture(true);
        return;
      } catch (e) {
        this.log("AudioWorklet unavailable, falling back:", e && e.message);
      }
    }
    this._startScriptProcessor();
    this.setCapture(true);
  },

  async _startWorklet() {
    const code = `
class SaphirCapture extends AudioWorkletProcessor {
  constructor() { super(); this.buf = new Float32Array(1024); this.n = 0; }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch) {
      for (let i = 0; i < ch.length; i++) {
        this.buf[this.n++] = ch[i];
        if (this.n === 1024) { this.port.postMessage(this.buf.slice()); this.n = 0; }
      }
    }
    return true;
  }
}
registerProcessor("saphir-capture", SaphirCapture);`;
    const url = URL.createObjectURL(new Blob([code], { type: "application/javascript" }));
    try {
      await this.ctx.audioWorklet.addModule(url);
    } finally {
      URL.revokeObjectURL(url);
    }
    const node = new AudioWorkletNode(this.ctx, "saphir-capture");
    node.port.onmessage = (e) => this._decodeBlock(e.data);
    this.mediaStream.connect(node);
    node.connect(this.silence);
    this.recorder = node;
  },

  _startScriptProcessor() {
    const Rec = this.ctx.createScriptProcessor ? "createScriptProcessor" : "createJavaScriptNode";
    const node = this.ctx[Rec](1024, 1, 1);
    this.mediaStream.connect(node);
    node.connect(this.silence);
    node.onaudioprocess = (e) => this._decodeBlock(e.inputBuffer.getChannelData(0));
    this.recorder = node;
  },

  // Mic self-test: play a short probe and listen for our own decode.
  // Returns true if this device can hear itself (loopback path works).
  async probe() {
    const stamp = Math.random().toString(16).slice(2, 6);
    const text = JSON.stringify({ t: "PROBE", q: stamp });
    return new Promise(async (resolve) => {
      this._probe = { text, resolve };
      // Keep listening while the probe plays: the only way to hear ourselves.
      try { await this.send(text, null, true); } catch (_) { this._probe = null; resolve(false); return; }
      setTimeout(() => {
        if (this._probe) { this._probe = null; resolve(false); }
      }, 6000);
    });
  },
  probeEat(text) {
    if (this._probe && text === this._probe.text) {
      const r = this._probe.resolve; this._probe = null; r(true); return true;
    }
    return false;
  },
  // RMS of the live mic signal (0..1). Lets the UI tell "the mic hears nothing"
  // apart from "the mic hears sound that ggwave cannot decode".
  micLevel() {
    if (!this.micAn) return 0;
    const buf = new Uint8Array(this.micAn.fftSize);
    this.micAn.getByteTimeDomainData(buf);
    let sum = 0;
    for (let i = 0; i < buf.length; i++) {
      const v = (buf[i] - 128) / 128;
      sum += v * v;
    }
    return Math.sqrt(sum / buf.length);
  },

  scope(canvas) {
    const g = canvas.getContext("2d");
    const mic = new Uint8Array(2048), tx = new Uint8Array(2048);
    const W = canvas.width, H = canvas.height;
    const draw = () => {
      requestAnimationFrame(draw);
      g.fillStyle = "#000"; g.fillRect(0, 0, W, H);
      g.strokeStyle = "#1c1c1c";
      g.beginPath(); g.moveTo(0, H / 2); g.lineTo(W, H / 2); g.stroke();
      if (this.micAn) {
        this.micAn.getByteTimeDomainData(mic);
        const peerLive = performance.now() < this._peerUntil;
        g.strokeStyle = peerLive ? this._peerColor : "#3d3d3d"; g.lineWidth = peerLive ? 1.5 : 1;
        g.beginPath();
        mic.forEach((v, i) => {
          const x = (i / mic.length) * W, y = (v / 255) * H;
          i ? g.lineTo(x, y) : g.moveTo(x, y);
        });
        g.stroke(); g.lineWidth = 1;
      }
      if (this.txAn && performance.now() < this._txUntil + 300) {
        this.txAn.getByteTimeDomainData(tx);
        g.strokeStyle = this._txColor; g.lineWidth = 1.5; g.beginPath();
        tx.forEach((v, i) => {
          const x = (i / tx.length) * W, y = (v / 255) * H;
          i ? g.lineTo(x, y) : g.moveTo(x, y);
        });
        g.stroke(); g.lineWidth = 1;
      }
    };
    draw();
  },
};
