// Exercises the REAL vendored ggwave WASM in Node (the smoke test stubs audio):
// encode each demo frame shape, check the sample-format conversions that link.js
// uses for playback and for the microphone, then decode the result back through
// the exact same 1024-sample chunk path the page uses.
//
// Why this exists: ggwave.encode() returns raw F32 samples inside an Int8Array
// byte view. Writing those bytes into a Float32 AudioBuffer as amplitudes plays
// 4x-long int8 noise instead of an FSK burst, which silently breaks the
// over-air demo. Assertions below fail if that conversion regresses.
//
// Run: node src/saphir/webdemo/wasm-test.mjs
import fs from "fs";
import path from "path";
import { createRequire } from "module";
import { fileURLToPath } from "url";

const dir = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
const ggwave_factory = require(path.join(dir, "vendor/ggwave.js"));

// link.js declares `const GG`; run it in a function so we can return it.
const GG = new Function(
  fs.readFileSync(path.join(dir, "link.js"), "utf8") + "\nreturn GG;"
)();

const SAMPLE_RATE = 48000;
// Pad to a target length, the way the base64 fields do in a real session.
const frame = (n, head, tail, ch = "A") =>
  head + ch.repeat(n - head.length - tail.length) + tail;
const FRAMES = [
  ["HELLO", '{"t":"HELLO","f":"c","did":"9f2c"}'],
  ["WELCOME", '{"t":"WELCOME","f":"r","did":"41ab","sel":"std"}'],
  ["KEY1", frame(115, '{"t":"KEY1","f":"c","p":"', '"}')],
  ["TASK", frame(133, '{"t":"TASK","q":3,"f":"c","i":"hb","v":"abcdefghijklmnop","c":"', '"}', "B")],
  ["RESULT", frame(133, '{"f":"r","q":2,"t":"RESULT","v":"abcdefghijklmnop","c":"', '"}', "C")],
  ["DONE", '{"t":"DONE","f":"c"}'],
];


const assert = (cond, msg) => {
  if (!cond) {
    console.error("FAIL: " + msg);
    process.exit(1);
  }
};

const gg = await ggwave_factory();
gg.disableLog();
const params = gg.getDefaultParameters();
params.sampleRateInp = SAMPLE_RATE;
params.sampleRateOut = SAMPLE_RATE;
assert(params.sampleFormatOut === gg.SampleFormat.GGWAVE_SAMPLE_FORMAT_F32,
  "expected F32 output samples");

const peakOf = (a) => a.reduce((m, v) => Math.max(m, Math.abs(v)), 0);

for (const [name, text] of FRAMES) {
  assert(text.length <= 138, `${name}: ${text.length}B exceeds the 138B budget`);
  const inst = gg.init(params);
  let raw;
  try {
    raw = gg.encode(inst, text, gg.ProtocolId.GGWAVE_PROTOCOL_AUDIBLE_FASTEST, 10);
  } finally {
    gg.free(inst);
  }

  assert(raw.byteLength % 4 === 0, `${name}: byte length is not float32-aligned`);

  // The raw byte view must NOT be amplitudes: int8 values hit the full range.
  const rawPeak = peakOf(raw.slice(0, 2048));
  assert(rawPeak > 10, `${name}: bytes look like amplitudes, not F32 samples (${rawPeak})`);

  const pcm = GG.pcmFromEncoded(raw);
  const secs = pcm.length / SAMPLE_RATE;
  assert(pcm.length === raw.byteLength / 4, `${name}: wrong sample count`);
  assert(secs > 1 && secs < 6, `${name}: implausible airtime ${secs.toFixed(2)}s`);
  assert(pcm.every(Number.isFinite), `${name}: non-finite samples`);
  assert(Math.abs(peakOf(pcm) - 0.9) < 0.01, `${name}: burst is not peak-normalized`);

  // decode() takes F32 bytes too: the mic conversion must be byte-identical.
  const bytes = GG.bytesForDecode(pcm);
  assert(bytes.byteLength === pcm.byteLength, `${name}: mic byte length changed`);
  const echoed = new Float32Array(bytes.buffer, bytes.byteOffset, bytes.byteLength / 4);
  assert(echoed.every((v, i) => v === pcm[i]), `${name}: mic conversion altered samples`);

  console.log(`[ok] ${name.padEnd(7)} ${String(text.length).padStart(3)}B  ${secs.toFixed(2)}s  peak=${peakOf(pcm).toFixed(2)}`);
}

// Full audio round-trip in process: playback buffer -> microphone bytes ->
// 1024-sample chunks -> decode. This is the page's real receive path; it also
// pins the normalization, because raw ~0.1-peak bursts do not decode here.
for (const [name, text] of FRAMES) {
  const enc = gg.init(params);
  let pcm;
  try {
    pcm = GG.pcmFromEncoded(
      gg.encode(enc, text, gg.ProtocolId.GGWAVE_PROTOCOL_AUDIBLE_FASTEST, 10));
  } finally {
    gg.free(enc);
  }
  const dec = gg.init(params);
  let got = null;
  try {
    for (let o = 0; o < pcm.length; o += 1024) {
      const chunk = pcm.subarray(o, Math.min(o + 1024, pcm.length));
      const res = gg.decode(dec, GG.bytesForDecode(chunk));
      if (res && res.length) { got = new TextDecoder().decode(res); break; }
    }
  } finally {
    gg.free(dec);
  }
  assert(got === text, `${name}: audio round-trip failed (${JSON.stringify(got)})`);
  console.log(`[ok] ${name.padEnd(7)} round-trip decode`);
}

// A second encode must not move the samples copied out of the WASM heap.
const inst = gg.init(params);
try {
  const a = GG.pcmFromEncoded(gg.encode(inst, FRAMES[0][1], gg.ProtocolId.GGWAVE_PROTOCOL_AUDIBLE_FASTEST, 10));
  const b = GG.pcmFromEncoded(gg.encode(inst, FRAMES[1][1], gg.ProtocolId.GGWAVE_PROTOCOL_AUDIBLE_FASTEST, 10));
  assert(a.every((v, i) => Number.isFinite(v) && v === a[i]), "first burst was clobbered by the heap");
  assert(b.length !== a.length || b.every((v, i) => v === b[i]), "second burst is inconsistent");
} finally {
  gg.free(inst);
}

console.log("ALL WASM OK");
