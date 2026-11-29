// Independent-peer regression test. Run: node src/saphir/webdemo/peer-test.mjs
//
// The bug this guards: app.js used to build BOTH sessions on every device and
// feed every decoded frame to both. A caller could hear its own HELLO and let
// the shadow receptionist answer locally, so the caller "completed" the
// exchange without the remote device. Here every burst is broadcast to all
// sessions on BOTH devices (worst-case self-hearing), yet each device must own
// exactly one role and the remote receptionist must be the one that executes.
import fs from "fs";
import vm from "vm";
import path from "path";
import { fileURLToPath } from "url";

const dir = path.dirname(fileURLToPath(import.meta.url));
const load = (f) => fs.readFileSync(path.join(dir, f), "utf8");

// Static guard: session construction must live in peers.js, never inline in
// app.js (the original bug was app.js building both roles on every device).
const appSrc = load("app.js");
if (!appSrc.includes("buildPeerSet(") || /new\s+SaphSession\s*\(/.test(appSrc)) {
  console.error("peer-test: app.js must build sessions via buildPeerSet(), not inline");
  process.exit(1);
}
// Static guard: no in-process peer feed. Cross-device traffic goes through the
// acoustic transport only; a shared-object shortcut once faked a completed call.
for (const f of ["session.js", "peers.js"]) {
  if (/\bdirectPeer\b/.test(load(f))) {
    console.error(`peer-test: ${f} still wires a direct (non-acoustic) peer`);
    process.exit(1);
  }
}

const ctx = vm.createContext({
  console, setTimeout, clearTimeout, process,
  crypto, TextEncoder, TextDecoder, URLSearchParams, btoa, atob,
  Uint8Array, Uint16Array, Uint32Array, Int8Array, ArrayBuffer, DataView,
});
vm.runInContext(load("crypto.js"), ctx);
vm.runInContext(
  load("session.js").replace("const ACK_TIMEOUT = 20000;", "const ACK_TIMEOUT = 300;"),
  ctx
);
vm.runInContext(load("peers.js"), ctx);

await vm.runInContext(`(async () => {
  const assert = (c, m) => { if (!c) { globalThis.__fail = m; throw new Error(m); } };
  const nap = (ms) => new Promise((r) => setTimeout(r, ms));

  const makeUI = (log) => ({
    say: () => {}, speak: async () => {}, sessionLine: () => {}, setMode: () => {},
    mood: () => {}, robotBeep: () => {}, chan: () => {},
    banner: (m) => log.banners.push(m), audit: () => {},
    blocked: (r) => log.blocked.push(r),
    unlockAttacks: () => (log.unlocked = true),
  });

  // Two independent devices. air() broadcasts every burst to every session on
  // both devices, modelling a speaker loud enough for each mic to hear itself.
  async function run(callerRoleOnA, tag, opts = {}) {
    const log = { blocked: [], banners: [], unlocked: false };
    const devA = buildPeerSet(callerRoleOnA ? "caller" : "receptionist", makeUI(log));
    const devB = buildPeerSet(callerRoleOnA ? "receptionist" : "caller", makeUI(log));

    // Role isolation is the regression guard: one device, one role.
    if (callerRoleOnA) {
      assert(devA.caller && devA.receptionist === null, tag + ": caller device has no shadow receptionist");
      assert(devB.receptionist && devB.caller === null, tag + ": receptionist device has no shadow caller");
    } else {
      assert(devA.receptionist && devA.caller === null, tag + ": receptionist device has no shadow caller");
      assert(devB.caller && devB.receptionist === null, tag + ": caller device has no shadow receptionist");
    }

    let tx = 0, dropFirstTask = !!opts.dropFirstTask, duplicateEvery = !!opts.duplicateEvery;
    let dropWelcomes = opts.interrupted ? 2 : 0;
    const taskQs = [], resultQs = [];
    globalThis.GG = {
      async send(text) {
        tx++;
        assert(text.length <= 138, tag + ": frame over budget " + text.length);
        const m = JSON.parse(text);
        if (dropWelcomes > 0 && m.t === "WELCOME") { dropWelcomes--; return 1; }
        if (dropFirstTask && m.t === "TASK") { dropFirstTask = false; return 1; }
        if (m.t === "TASK") taskQs.push(m.q);
        if (m.t === "RESULT") resultQs.push(m.q);
        const deliver = () => {
          for (const dev of [devA, devB])
            for (const s of dev.active) s.onAir(text);
          if (duplicateEvery) setTimeout(() => {
            for (const dev of [devA, devB])
              for (const s of dev.active) s.onAir(text);
          }, 8);
        };
        setTimeout(deliver, 5);
        return 1;
      },
      setCapture() {}, micActive: true, micHealthy: () => true,
      resumeAudio: async () => true, restartMic: async () => true,
    };

    let caller = callerRoleOnA ? devA.caller : devB.caller;
    let recep = callerRoleOnA ? devB.receptionist : devA.receptionist;
    await caller.startCall();
    await nap(400);
    assert(caller.done, tag + ": caller completed");
    assert(log.unlocked, tag + ": attacks unlocked after a real result");
    assert(log.blocked.length === 0, tag + ": no false blocks " + JSON.stringify(log.blocked));
    assert(recep.inventory.dbl.left === 2, tag + ": exactly one booking, left=" + recep.inventory.dbl.left);
    // A RESULT must echo the request's sequence; otherwise a receptionist that
    // restarted its own counter collides with the caller's replay cache and
    // the caller silently shows a stale result.
    assert(taskQs.length === resultQs.length,
      tag + ": every TASK answered (" + taskQs.length + " vs " + resultQs.length + ")");
    for (let i = 0; i < taskQs.length; i++)
      assert(taskQs[i] === resultQs[i],
        tag + ": RESULT q " + resultQs[i] + " != TASK q " + taskQs[i]);

    if (opts.secondCall) {
      // Receptionist device refreshed: brand-new session, sequence counter 0.
      const fresh = new SaphSession("receptionist", makeUI(log));
      if (callerRoleOnA) { devB.receptionist = fresh; devB.active = [fresh]; }
      else { devA.receptionist = fresh; devA.active = [fresh]; }
      recep = fresh;
      await caller.startCall();
      await nap(400);
      assert(caller.done, tag + ": second call completed after peer refresh");
      assert(recep.inventory.dbl.left === 2,
        tag + ": second call executed exactly once, left=" + recep.inventory.dbl.left);
    }
    console.log(tag + " OK (tx=" + tx + ")");
  }

  await run(true, "phone-caller -> laptop-receptionist");
  await run(false, "laptop-caller -> phone-receptionist");
  await run(true, "lossy first TASK", { dropFirstTask: true });
  await run(false, "duplicate acoustic frames", { duplicateEvery: true });
  await run(true, "interrupted handshake (lost WELCOMEs)", { interrupted: true });
  await run(false, "receptionist refreshed between calls", { secondCall: true });
  console.log("ALL PEER OK");
})()`, ctx);

if (ctx.__fail) process.exit(1);
