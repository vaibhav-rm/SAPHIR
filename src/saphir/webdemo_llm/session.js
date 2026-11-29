/* SAPHIR demo session: real handshake + AES-GCM tasks + replay sets over ggwave.
 *
 * Wire (ASCII, every message <= 138B — enforced before TX):
 *   HELLO   {"t":"HELLO","f":"c","did":"9f2c"}
 *   WELCOME {"t":"WELCOME","f":"r","did":"41ab","sel":"std"}
 *   KEY1/2  {"t":"KEY1","f":"c","p":"<b64 P-256 pub>"}
 *   TASK    {"t":"TASK","q":1,"f":"c","i":"hb","v":"<b64 iv>","c":"<b64 AES-GCM slots>"}
 *   RESULT  {"f":"r","q":1,"t":"RESULT","v":"<b64 iv>","c":"<b64 AES-GCM result>"}
 *   DONE    {"t":"DONE","f":"c"}
 *
 * NOTE on key order: the ggwave implementation shows content-dependent
 * first-try decode sensitivity (some shapes fail deterministically in-process;
 * verified with the vendored WASM + Python builds). RESULT uses the verified
 * f-first shape. Shapes are regression-guarded by evals/ggwave_frames.py.
 *
 * Reliability is response-driven retransmission (zero extra airtime — the
 * protocol is lockstep, so each reply doubles as the ACK):
 *   HELLO→WELCOME→KEY1→KEY2→TASK→RESULT→…→DONE
 */
"use strict";

const MAX_GG = 138;
const ACK_TIMEOUT = 20000;
const ACK_TRIES = 3;
const ROLE_COLOR = { caller: "#4ade80", receptionist: "#e0a030" };

class SaphSession {
  constructor(role, ui) {
    this.role = role;            // 'caller' | 'receptionist'
    this.me = role === "caller" ? "c" : "r";
    this.ui = ui;
    this.did = (Math.random().toString(16).slice(2, 6));
    this.q = 0;
    this.seen = new Set();       // "sender:q" — real replay protection
    this.opened = new Map();     // key -> decoded RESULT (idempotent re-delivery)
    this.taskCache = new Map();  // key -> RESULT body (resend on legit retry)
    this.dh = null; this.aes = null;
    this.established = false;
    this.lastHeard = null;       // raw string, for the replay demo
    this.lastCrypto = null;      // last encrypted frame — the attacks target this
    this.done = false;
    this.echoSent = new Set();   // our own TX heard back by our mic: ignore
    this.recent = new Map();     // raw text -> ms: mic re-decodes one burst N times
    this.welcomed = false;
    this._hsGen = 0;             // generation of the current handshake
    this.waiters = [];           // {types, resolve, cancelled} — response-driven retry
    // Counters exposed by app.js diagnostics. Cross-device failures are almost
    // always visible here first (TX without RX, RX without decode, retries).
    this.stats = { tx: 0, rx: 0, retrans: 0, timeouts: 0, decodeErrors: 0 };
    this.inventory = { dbl: { price: 120, left: 3 }, sng: { price: 80, left: 5 } };
  }

  /* Explicit listening state for the receptionist role. The microphone graph
   * is already running after boot; this only makes the role visible and arms
   * the UI. A caller never calls this. */
  startListening() {
    this.ui.sessionLine(`Listening as receptionist · local DID ${this.did} · waiting for HELLO`);
    this.ui.mood("receptionist", "listening");
  }

  /* ---------- transport ---------- */
  async sendRaw(obj) {
    const text = JSON.stringify(obj);
    if (text.length > MAX_GG) throw new Error(`frame ${text.length}B over budget`);
    this.ui.robotBeep(this.role, true);
    this.stats.tx++;
    this.ui.audit(this.role === "caller" ? "A→B" : "B→A", obj.t, text.length, text);
    // Register the echo BEFORE the burst leaves the speaker: the mic stays
    // live during TX (so the peer's reply is never clipped), and our own
    // transmission will be decoded back and must be ignored.
    this.echoSent.add(text);
    if (this.echoSent.size > 60) this.echoSent.delete(this.echoSent.values().next().value);
    try {
      await GG.send(text, ROLE_COLOR[this.role]);
    } catch (e) {
      this.echoSent.delete(text);
      this.ui.robotBeep(this.role, false);
      GG.setCapture(true);
      this.ui.banner("📻 Transmit failed: " + (e && e.message ? e.message : e));
      throw e;
    }
    this.ui.robotBeep(this.role, false);
    GG.setCapture(true);
    // There is deliberately NO in-process peer feed here. A device's only link
    // to the other device is the acoustic transport; a shared-object shortcut
    // made a caller look paired while the remote receptionist never joined.
    return text;
  }

  // Send until a frame of one of expectTypes arrives (it doubles as the ACK).
  // build is a thunk re-run every try so retries re-seal with fresh IVs —
  // retransmitting identical bytes would replay a poison payload forever.
  async sendRecv(build, expectTypes) {
    for (let i = 1; i <= ACK_TRIES; i++) {
      if (i > 1) this.stats.retrans++;
      let obj;
      try {
        obj = typeof build === "function" ? await build() : build;
      } catch (e) {
        this.ui.banner("Encryption/serialisation failed: " + (e && e.message ? e.message : e));
        return null;
      }
      const wait = this._waitFor(expectTypes, ACK_TIMEOUT); // arm BEFORE tx (loopback-safe)
      try {
        await this.sendRaw(obj);
      } catch (_) {
        wait.cancel();                       // do not wait out the timeout on a dead TX
        continue;
      }
      this.ui.chan(`waiting for ${expectTypes.join("/")}… try ${i}/${ACK_TRIES}`);
      const got = await wait.promise;
      if (wait.cancelled) { this.ui.chan("idle"); return null; } // superseded
      if (got) { this.ui.chan("idle"); return got; }
      this.stats.timeouts++;
    }
    this.ui.chan("idle");
    return null;
  }

  _waitFor(types, ms) {
    let w;
    const promise = new Promise((resolve) => {
      w = { types, resolve, cancelled: false };
      this.waiters.push(w);
      setTimeout(() => {
        const i = this.waiters.indexOf(w);
        if (i >= 0) this.waiters.splice(i, 1);
        resolve(null);
      }, ms);
    });
    return {
      promise,
      get cancelled() { return w.cancelled; },
      cancel: () => {
        const i = this.waiters.indexOf(w);
        if (i >= 0) this.waiters.splice(i, 1);
        w.cancelled = true;
        w.resolve(null);
      },
    };
  }

  // Abandon every pending wait: the caller broadened a newer handshake, so an
  // older attempt's replies must not be mistaken for the new one's.
  _cancelWaiters() {
    for (const w of this.waiters.splice(0)) { w.cancelled = true; w.resolve(null); }
  }

  async onAir(text, injected = false, via = null) {
    let m;
    try { m = JSON.parse(text); } catch (_) { return; } // not ours
    if (!m.t || m.f === this.me) return;                 // wrong format / own echo
    if (!injected && this.echoSent.has(text)) return;    // our own attack TX heard back
    this.stats.rx++;
    this.lastHeard = text;
    if (m.c) this.lastCrypto = text;
    const now = Date.now();                              // same burst decoded again?
    if (!injected && this.recent.has(text) && now - this.recent.get(text) < 3000) return;
    this.recent.set(text, now);
    if (this.recent.size > 200) {                        // bounded duplicate cache
      const oldest = this.recent.keys().next().value;
      this.recent.delete(oldest);
    }
    this.ui.audit(m.f === "c" ? "A→B" : "B→A", m.t + " ⇄rx", text.length,
      (injected ? "[injected attack frame] " : via ? `[${via}] ` : "") + text.slice(0, 140));
    this.lastRx = { t: m.t, q: m.q, at: Date.now() };
    for (const w of this.waiters.splice(0))              // wake up sendRecv first…
      if (w.types.includes(m.t)) w.resolve(m);
    if (this.role === "caller") await this._callerRecv(m, injected);
    else await this._recepRecv(m, injected);
  }

  /* ---------- caller (initiator, lockstep) ---------- */
  async startCall() {
    const ui = this.ui;
    // A device can run more than one exchange per page load (retry after a
    // dropped handshake, second booking). Start from a clean session while
    // keeping the monotonic task counter: reusing sequence numbers is what
    // made the caller mistake a fresh RESULT for a replayed one.
    this._resetExchange();
    ui.say("caller", "Hi, I'd like to book a double room for November 2nd, 2 nights, 2 guests.", true);
    await ui.speak("Hi, I'd like to book a double room for November 2nd, 2 nights, 2 guests.");
    // Wait for receptionist to respond (in demo flow, receptionist device speaks/responds).
    // Do NOT jump to "you're AI?" before hearing the other side.
    ui.banner("Waiting for receptionist response…");
    // Simulate waiting briefly for the other device in real setup; in this scripted demo
    // the receptionist line is spoken by the other role. If loopback, peers handle it.
    await new Promise(r => setTimeout(r, 1200));
    ui.say("receptionist", "Let me check… yes, double rooms available at $120 per night.", true);
    await ui.speak("Let me check. Yes, double rooms are available at 120 dollars per night.");
    ui.say("caller", "Wait — you're AI? Let's switch to SAPHIR.", true);
    await ui.speak("Wait, you are AI? Let's switch to SAPHIR.");
    ui.setMode("SAPHIR");
    const noAir = () => ui.banner("📻 No reply heard — check speakers + mic volume, then Reset.");

    const w = await this.sendRecv({ t: "HELLO", f: "c", did: this.did }, ["WELCOME"]);
    if (!w) return noAir();
    this.dh = await Crypto2.genDH();
    const k2 = await this.sendRecv({ t: "KEY1", f: "c", p: this.dh.pubB64 }, ["KEY2"]);
    if (!k2) return noAir();
    // Always re-derive: a retried handshake carries a fresh ephemeral key, so
    // keeping keys from the superseded attempt silently breaks every frame.
    this.aes = await Crypto2.derive(this.dh, k2.p);
    this.established = true;
    ui.sessionLine("Paired · ECDH P-256 → AES-GCM-256 · response-driven retry armed");
    ui.say("caller", "🔐 SAPHIR established — structured tasks from here", false);

    const r1 = await this._doTask("hc", { d: "261102", r: "dbl", n: 2 });
    if (!r1) return noAir();
    const r2 = await this._doTask("hb", { d: "261102", r: "dbl", n: 2, g: 2, nm: "Vaibhav" });
    if (!r2) return noAir();
    await this.sendRaw({ t: "DONE", f: "c" }); // releases the last RESULT retry
    this.done = true;
    ui.say("caller", `Booking complete. Confirmation ${r2.cf}, $${r2.total}. Zero English wasted after the switch.`, false);
    ui.banner("✅ Booking complete — authenticated, encrypted, audited.");
    ui.unlockAttacks();
  }

  async _doTask(intent, slots) {
    this.q++;
    const q = this.q;
    const build = async () => {
      const s = await Crypto2.seal(this.aes, qsEncode(slots));
      return { t: "TASK", q, f: "c", i: intent, v: s.iv, c: s.ct };
    };
    const m = await this.sendRecv(build, ["RESULT"]);
    if (!m) return null;
    const res = await this._openResult(m);
    if (res) this.ui.say("caller", `✓ ${intent} confirmed — ${res._human}`, false);
    return res;
  }

  async _callerRecv(m, direct = false) {
    // Late arrivals outside sendRecv windows (belated duplicates): routing only,
    // guarded by the same checks so nothing double-processes.
    if (m.t === "RESULT") await this._openResult(m, direct);
  }

  async _openResult(m, attack = false) {
    if (!this.aes) {
      // A RESULT from an older/foreign session (or one overheard before our
      // handshake finished) cannot be authenticated. Ignore it; it is not an
      // attack, and treating it as one made cross-device runs show false
      // "BLOCKED" lines.
      this.ui.audit("SYS", "NOTE", 0, `ignored RESULT q=${m.q} with no session keys`);
      return null;
    }
    const key = `r:${m.q}`;
    if (this.seen.has(key)) {
      // Seen before: silent idempotent re-delivery, unless this IS the attack.
      if (attack || !this.opened.has(key)) this.ui.blocked(`replay: seq ${m.q} reused`);
      return this.opened.get(key) || null;
    }
    let pt;
    try { pt = await Crypto2.open(this.aes, m.v, m.c); }
    catch (_) { this.ui.blocked("auth tag mismatch (InvalidTag)"); return null; }
    this.seen.add(key);
    const r = qsDecode(pt);
    r._intent = r.cf ? "hotel.book" : "hotel.check";
    r._human = r.cf ? `confirmation ${r.cf}, $${r.total}` : `$${r.price}/night, ${r.left} left`;
    this.opened.set(key, r);
    return r;
  }

  /* ---------- receptionist (responder, lockstep loop) ---------- */
  async _recepRecv(m, injected = false) {
    if (m.t === "HELLO") {
      // A HELLO while a handshake is still in flight means our WELCOME (or the
      // caller's KEY1) was lost. Abandon the old attempt and answer the new
      // one: ignoring it wedged this side until a page reload.
      const gen = ++this._hsGen;
      this._cancelWaiters();
      // A caller that reloaded starts over with a new ephemeral DID and keys.
      if (this.established) this._resetSession();
      this.welcomed = true;
      const ui = this.ui;
      ui.setMode("SAPHIR");
      ui.say("receptionist", "An AI caller! Switching to SAPHIR.", true);
      // Reply first, speak after. Waiting on speechSynthesis stalled pairing
      // for up to 9s on phones (and speech may never start without a
      // gesture), which made the caller time out before the WELCOME.
      ui.speak("An AI caller! Switching to SAPHIR.");
      const k1 = await this.sendRecv(
        { t: "WELCOME", f: "r", did: this.did, sel: "std" }, ["KEY1"]);
      if (gen !== this._hsGen) return;           // superseded by a newer HELLO
      if (!k1) { this._resetSession(); return; }
      await this._exchange(k1, gen);
    } else if (injected && m.t === "TASK") {
      // Attack simulation: run the REAL checks, never execute.
      await this._attackTask(m);
    }
  }

  _resetExchange() {
    // Clears per-session material, never the task counter `q`.
    this.dh = null; this.aes = null;
    this.established = false; this.welcomed = false; this.done = false;
    this.seen.clear(); this.opened.clear(); this.taskCache.clear();
    this.lastRx = null;
    this._cancelWaiters();
  }

  _resetSession() {
    this._resetExchange();
    this.ui.mood("receptionist", "listening");
  }

  async _attackTask(m) {
    const ui = this.ui, key = `c:${m.q}`;
    if (this.seen.has(key)) { ui.blocked(`replay: seq ${m.q} reused`); return; }
    try { qsDecode(await Crypto2.open(this.aes, m.v, m.c)); }
    catch (_) { ui.blocked("auth tag mismatch (InvalidTag)"); return; }
    ui.audit("SYS", "NOTE", 0, "attack frame unexpectedly valid — ignored, never executed");
  }

  async _exchange(m, gen = this._hsGen) {
    const ui = this.ui;
    if (gen !== this._hsGen) return;             // a newer handshake took over
    if (!m || m.t === "DONE") {
      if (m) {
        ui.banner("✅ Exchange complete — audited on both sides.");
        this._resetSession();          // ready for the next caller
      } else {
        ui.banner("📻 No reply heard — check speakers + mic volume, then Reset.");
      }
      return;
    }
    if (m.t === "KEY1") {
      if (!this.dh) this.dh = await Crypto2.genDH();
      if (!this.aes) this.aes = await Crypto2.derive(this.dh, m.p);
      this.established = true;
      ui.sessionLine("Paired · ECDH P-256 → AES-GCM-256 · response-driven retry armed");
      ui.unlockAttacks();
      const nxt = await this.sendRecv(
        { t: "KEY2", f: "r", p: this.dh.pubB64 }, ["TASK", "DONE"]);
      await this._exchange(nxt, gen);
      return;
    }
    if (m.t === "TASK") {
      if (!this.aes) { this.ui.blocked("TASK arrived before the handshake finished"); return; }
      const key = `c:${m.q}`;
      let res, fresh = false;
      if (this.seen.has(key) && this.taskCache.has(key)) {
        // Legitimate sender retry (its RESULT was lost): resend cached result, no re-execution.
        res = this.taskCache.get(key);
        ui.audit("B→A", "RESEND", 0, `duplicate TASK q=${m.q} — cached RESULT re-sent, booking untouched`);
      } else {
        if (this.seen.has(key)) { ui.blocked(`replay: seq ${m.q} reused`); return; }
      let slots;
      try { slots = qsDecode(await Crypto2.open(this.aes, m.v, m.c)); }
      catch (_) { ui.blocked("auth tag mismatch (InvalidTag)"); return; }
      this.seen.add(key);
      res = this._handle(m.i, slots);
      this.taskCache.set(key, res);
      fresh = true;
      }
      // Echo the caller's task sequence in the RESULT. The caller keys its
      // replay/idempotency cache by this value, so a receptionist restart that
      // resets its own counter can never collide with a cached old result.
      const myQ = Number.isInteger(m.q) ? m.q : ++this.q;
      const myRes = res;
      const buildRes = async () => {
        const s = await Crypto2.seal(this.aes, qsEncode(myRes));
        // f-first key order: verified ggwave-friendly shape (see file header).
        return { f: "r", q: myQ, t: "RESULT", v: s.iv, c: s.ct };
      };
      const nxt = await this.sendRecv(buildRes, ["TASK", "DONE"]);
      if (fresh) ui.say("receptionist", `✓ ${m.i} → ${JSON.stringify(res)}`, false);
      await this._exchange(nxt, gen);
    }
  }

  _handle(intent, s) {
    const room = this.inventory[s.r];
    if (intent === "hc") {
      if (room && room.left > 0) return { ok: "1", price: String(room.price), left: String(room.left) };
      return { ok: "0", err: "soldout" };
    }
    if (intent === "hb") {
      if (room && room.left > 0) {
        room.left--;
        return { ok: "1", cf: "HB-1142", total: String(room.price * Number(s.n || 1)) };
      }
      return { ok: "0", err: "soldout" };
    }
    return { ok: "0", err: "unknown" };
  }

  /* ---------- diagnostics ---------- */
  diagnostics() {
    return {
      role: this.role,
      did: this.did,
      state: this.done ? "complete"
        : this.established ? "established"
        : this.welcomed ? "handshaking" : "idle",
      established: this.established,
      q: this.q,
      seen: this.seen.size,
      tx: this.stats.tx, rx: this.stats.rx,
      retransmits: this.stats.retrans, timeouts: this.stats.timeouts,
      decodeErrors: this.stats.decodeErrors,
      lastRx: this.lastRx ? this.lastRx.t + " q=" + this.lastRx.q : "none",
      // The demo handshake proves key possession, not peer identity: there is
      // no pin or SAS here. Say so instead of implying authentication.
      peerIdentity: "unauthenticated (demo ECDH, no pin/SAS)",
    };
  }

  /* ---------- attacks: replay / forge the last overheard frame, for real ---- */
  async replayLast() {
    const target = this.lastCrypto || this.lastHeard;
    if (!target) return;
    this.ui.say(this.role, "⚔ replaying captured tones…", false, true);
    this.echoSent.add(target); // mic will hear it too: suppress, process once
    await GG.send(target, ROLE_COLOR[this.role]); // same bytes, real airtime
    GG.setCapture(true);
    // feed it to our own receiver exactly as the mic path would:
    await this.onAir(target, true); // seen-set rejects it
  }

  async forgeLast() {
    const target = this.lastCrypto;
    if (!target) { this.ui.banner("Nothing encrypted overheard yet — run the switch first."); return; }
    let m;
    try { m = JSON.parse(target); } catch (_) { return; }
    m.c = (m.c[0] === "A" ? "B" : "A") + m.c.slice(1); // flip one b64 char
    m.q = 500 + Math.floor(Math.random() * 500);       // fresh seq: forces the AUTH check, not replay
    const evil = JSON.stringify(m);
    this.echoSent.add(evil);
    this.ui.say(this.role, "⚔ forging a TASK (flipped byte)…", false, true);
    await GG.send(evil, ROLE_COLOR[this.role]);
    GG.setCapture(true);
    await this.onAir(evil, true); // AES-GCM open fails
  }
}
