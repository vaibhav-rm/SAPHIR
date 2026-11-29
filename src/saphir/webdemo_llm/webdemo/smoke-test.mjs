// Headless tests for the web demo. Run: node src/saphir/webdemo/smoke-test.mjs
// Scenario A (air works): loopback delivery, real crypto, one injected TASK
//   loss (retry must save it), then all four attacks.
// Scenario C (re-pair): a reloaded caller pairs with the same receptionist and
//   books again, instead of the phone staying deaf after one exchange.
// Scenario D (interrupted handshake): the first two WELCOMEs are lost, so the
//   caller retries HELLO and the receptionist must restart rather than wedge.
// Scenario B (deaf mic): NO delivery at all. The caller must fail loudly; a
//   simulated in-process peer feed used to fake success here and is gone.
// All completing scenarios must have zero false blocks and the expected stock.
import fs from "fs";
import vm from "vm";
import path from "path";
import { fileURLToPath } from "url";

const dir = path.dirname(fileURLToPath(import.meta.url));
const load = (f) => fs.readFileSync(path.join(dir, f), "utf8");

const ctx = vm.createContext({
  console, setTimeout, clearTimeout, process,
  crypto, TextEncoder, TextDecoder, URLSearchParams, btoa, atob,
  // outer-realm typed arrays: Node WebCrypto rejects foreign-realm views
  Uint8Array, Uint16Array, Uint32Array, Int8Array, ArrayBuffer, DataView,
});
vm.runInContext(load("crypto.js"), ctx);
vm.runInContext(
  load("session.js").replace("const ACK_TIMEOUT = 20000;", "const ACK_TIMEOUT = 400;"),
  ctx
);

await vm.runInContext(`(async () => {
  const assert = (c, m) => { if (!c) { globalThis.__fail = m; throw new Error(m); } };
  const nap = (ms) => new Promise((r) => setTimeout(r, ms));

  function makeUI(log) {
    return {
      say: () => {}, speak: async () => {}, sessionLine: () => {}, setMode: () => {},
      mood: () => {}, robotBeep: () => {}, chan: () => {},
      banner: (m) => log.banners.push(m), audit: () => {},
      blocked: (r) => log.blocked.push(r),
      unlockAttacks: () => (log.unlocked = true),
    };
  }

  async function scenario(deaf, tag, opts = {}) {
    const log = { blocked: [], banners: [], unlocked: false };
    const ui = makeUI(log);
    const caller = new SaphSession("caller", ui);
    const recep = new SaphSession("receptionist", ui);
    let dropNextTask = !deaf && !opts.interrupted, txCount = 0, maxLen = 0;
    let dropWelcomes = opts.interrupted ? 2 : 0;
    globalThis.GG = {
      async send(text) {
        txCount++; maxLen = Math.max(maxLen, text.length);
        assert(text.length <= 138, tag + ": frame over budget: " + text.length);
        const m = JSON.parse(text);
        if (deaf) { await nap(2); return; }        // mic hears nothing at all
        if (dropWelcomes > 0 && m.t === "WELCOME") { dropWelcomes--; await nap(2); return; }
        if (dropNextTask && m.t === "TASK") { dropNextTask = false; await nap(2); return; }
        const dst = m.f === "c" ? recep : caller;
        setTimeout(() => dst.onAir(text), 5);
        await nap(2);
      },
      setCapture() {},
    };
    await caller.startCall();
    await nap(120);
    if (deaf) {
      assert(!caller.done, tag + ": caller must NOT report success with no air");
      assert(caller.stats.timeouts >= 3, tag + ": HELLO retries timed out");
      assert(log.banners.some((b) => /No reply/.test(b)), tag + ": failure surfaced");
      console.log(tag + " OK (fails loudly, tx=" + txCount + ")");
      return { caller, recep, log, ui };
    }
    assert(log.unlocked, tag + ": booking completed");
    assert(log.blocked.length === 0, tag + ": no false blocks: " + JSON.stringify(log.blocked));
    assert(recep.inventory.dbl.left === 2, tag + ": exactly one booking");
    console.log(tag + " OK (tx=" + txCount + ", maxFrame=" + maxLen + "B)");
    return { caller, recep, log, ui };
  }

  const a = await scenario(false, "air");
  assert(a.caller && a.recep, "scenario A sessions");
  // attacks on the air scenario (lastCrypto = RESULT / TASK)
  const { caller, recep, log } = a;
  await caller.replayLast(); await nap(30);
  assert(log.blocked.length === 1, "caller replay blocked");
  await caller.forgeLast(); await nap(30);
  assert(log.blocked.length === 2, "caller forgery blocked");
  await recep.replayLast(); await nap(30);
  assert(log.blocked.length === 3, "recep replay blocked");
  await recep.forgeLast(); await nap(30);
  assert(log.blocked.length === 4, "recep forgery blocked");
  console.log("attacks OK");

  // Scenario C: the first exchange left the receptionist reset; a new caller
  // (fresh ephemeral keys, as after a page reload) must be able to pair again.
  {
    const caller2 = new SaphSession("caller", a.ui);
    let tx = 0;
    globalThis.GG = {
      async send(text) {
        tx++;
        assert(text.length <= 138, "re-pair: frame over budget: " + text.length);
        const m = JSON.parse(text);
        (m.f === "c" ? a.recep : caller2).onAir(text);
        await nap(2);
      },
      setCapture() {},
    };
    await caller2.startCall();
    await nap(80);
    assert(caller2.done, "re-pair: second caller completed");
    assert(a.recep.inventory.dbl.left === 1,
      "re-pair: expected two bookings total, left=" + a.recep.inventory.dbl.left);
    assert(a.log.blocked.length === 4, "re-pair: no false blocks");
    console.log("re-pair OK (tx=" + tx + ")");
  }

  // Scenario D: the first two WELCOMEs are lost. The caller's HELLO retry must
  // restart the receptionist's half-open handshake instead of wedging it.
  await scenario(false, "interrupted-handshake", { interrupted: true });

  await scenario(true, "deaf-mic");
  console.log("ALL SMOKE OK");
})()`, ctx);

if (ctx.__fail) process.exit(1);
