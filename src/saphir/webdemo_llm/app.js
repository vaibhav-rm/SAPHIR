/* SAPHIR demo app: roles (?role=caller|receptionist|both), boot, buttons. */
"use strict";

const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);

const UI = {
  frames: 0, bytes: 0, blocked: 0,

  say(role, text, english, attack = false) {
    const senderCls = english ? "" : role === "caller" ? " from-c" : " from-r";
    const show = (panel, cls) => {
      const d = document.createElement("div");
      d.className = `msg ${cls}` + (attack ? " attack" : "") + (english ? "" : " beep") + senderCls;
      d.textContent = text;
      const box = $(panel === "caller" ? "feedC" : "feedR");
      box.appendChild(d); box.scrollTop = box.scrollHeight;
    };
    show(role, "me");
    show(role === "caller" ? "receptionist" : "caller", "them");
    if (english) this.mood(role, "speaking");
  },
  speak(text) {
    if (!("speechSynthesis" in window)) return Promise.resolve();
    speechSynthesis.cancel();
    return new Promise((resolve) => {
      const u = new SpeechSynthesisUtterance(text);
      u.rate = 1.08; u.onend = resolve; u.onerror = resolve;
      speechSynthesis.speak(u);
      setTimeout(resolve, 9000); // never hang the demo
    });
  },
  setMode(mode) {
    const b = $("modebanner");
    b.textContent = mode;
    b.className = "mode " + (mode === "SAPHIR" ? "saphir" : "english");
    if (mode === "SAPHIR") {
      b.classList.add("glitch");
      setTimeout(() => b.classList.remove("glitch"), 900);
    }
  },
  mood(role, m) {
    const el = $(role === "caller" ? "dotC" : "dotR");
    if (!el) return;
    el.classList.remove("speaking", "beeping", "listening", "blocked");
    if (m) el.classList.add(m);
  },
  robotBeep(role, on) { this.mood(role, on ? "beeping" : null); },
  sessionLine(t) { $("sessline").textContent = t; },
  chan(t) { $("chanline").textContent = t; },
  banner(t) {
    const b = $("banner"); b.textContent = t; b.hidden = false;
    clearTimeout(this._t); this._t = setTimeout(() => (b.hidden = true), 9000);
  },
  audit(dir, type, nbytes, text) {
    this.frames++; this.bytes += nbytes;
    $("mFrames").textContent = this.frames;
    $("mBytes").textContent = this.bytes;
    const lf = $("lastframe");
    if (lf && type) lf.textContent = type + " · " + dir + " · " + nbytes + "B";
    const li = document.createElement("li");
    li.innerHTML = `<b>[${dir}] ${type}</b> · ${nbytes}B<br><code>${text}</code>`;
    $("audit").prepend(li);
  },
  // Everything needed to tell handshake from transmission from decode from
  // authentication failures. Never includes keys or plaintext payloads.
  diag() {
    const el = $("diagtext");
    if (!el || !peers) return;
    const h = GG.health();
    const s = peers.active[0] ? peers.active[0].diagnostics() : {};
    el.textContent = [
      `role            : ${role}  (this device ${role === "both" ? "runs BOTH — loopback self-test only" : "owns ONE role"})`,
      `audio context   : ${h.audio} @ ${h.sampleRate}Hz   tx=${h.tx}`,
      `microphone      : ${h.mic}   blocks=${h.blocks} decodes=${h.decodes} decodeErrors=${h.decodeErrors} lastBlock=${h.lastBlockAgeMs}ms`,
      `protocol state  : ${s.state}  established=${s.established} did=${s.did}`,
      `frames          : tx=${s.tx} rx=${s.rx} retransmits=${s.retransmits} timeouts=${s.timeouts}`,
      `last rx         : ${s.lastRx}`,
      `peer identity   : ${s.peerIdentity}`,
      h.error ? `last error      : ${h.error}` : null,
    ].filter(Boolean).join("\n");
  },
  blocked(reason) {
    this.blocked++;
    $("mBlocked").textContent = this.blocked;
    const li = document.createElement("li");
    li.className = "bad";
    li.innerHTML = `<b>🛡 BLOCKED</b> · ${reason}`;
    $("audit").prepend(li);
    this.banner(`🛡 Attack blocked — ${reason}`);
    const r = role === "receptionist" ? "receptionist" : "caller";
    this.mood(r, "blocked");
    setTimeout(() => this.mood(r, null), 1600);
  },
  unlockAttacks() { $("btnReplay").disabled = $("btnForge").disabled = false; },
};

let role = params.get("role") || null;
let peers = null, booted = false;

async function boot() {
  if (booted) return true; booted = true;
  let ctx;
  try {
    ctx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 48000 });
  } catch (e) {
    // Some Android builds reject a forced 48kHz context. Falling back to the
    // device default is better than a dead Start button with no explanation.
    try {
      ctx = new (window.AudioContext || window.webkitAudioContext)();
      UI.banner("⚠ 48kHz audio unsupported — using the device's default rate (" +
                ctx.sampleRate + "Hz).");
    } catch (e2) {
      booted = false;
      UI.banner("⚠ Audio unavailable (" + (e2 && e2.message ? e2.message : e2) +
                "). This page needs a secure context (https or localhost) and a working speaker.");
      return false;
    }
  }
  // Start is a user gesture: unlock output now, and again after the page wakes.
  if (ctx.state !== "running") { try { await ctx.resume(); } catch (_) {} }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    GG.resumeAudio().then(() => {
      if (!GG.micActive) GG.restartMic().catch(() => {});
    }).catch(() => {});
  });
  await GG.init(ctx);
  GG.scope($("wave"));
  try { await GG.startMic(); }
  catch (e) {
    UI.banner("⚠ Mic blocked — allow microphone access, then Reset. (localhost or HTTPS required)");
  }
  GG.onMicLost = (reason) => {
    UI.banner("⚠ Microphone lost (" + reason + ") — listening stopped. Reconnect the mic or Reset.");
  };
  GG.onMicBack = () => UI.banner("Microphone is live again — listening resumed.");
  // One watchdog for both silent failure modes (suspended context, dead mic
  // graph). It reports only when it actually acts, so it does not spam.
  let lastWatch = "ok";
  setInterval(async () => {
    const w = await GG.watchdog();
    if (w !== lastWatch) {
      lastWatch = w;
      if (w === "capture-restarted") UI.banner("Microphone capture stalled — restarted automatically.");
      else if (w === "capture-stalled") UI.banner("⚠ Microphone is not delivering audio — check the device and permission.");
      else if (w.startsWith("audio-")) UI.banner("⚠ Audio context is " + w.slice(6) + " — tap the page, then Reset.");
    }
  }, 1000);
  setInterval(() => UI.diag(), 1000);
  // Capture health in the header: 0 blk/s means the mic graph died, while
  // blocks without decodes means the tones are arriving but not decoding.
  let lastBlocks = 0, lastTick = performance.now();
  setInterval(() => {
    const now = performance.now();
    const rate = Math.round(((GG.blocks - lastBlocks) * 1000) / Math.max(now - lastTick, 1));
    lastBlocks = GG.blocks; lastTick = now;
    const lab = $("miclabel");
    if (!lab) return;
    if (!GG.micActive) { lab.textContent = "mic lost"; return; }
    if (!GG.capturing) return;
    lab.textContent = GG.ctx && GG.ctx.state !== "running"
      ? "mic paused · audio " + GG.ctx.state
      : `mic live · ${rate} blk/s · ${GG.decodes} frames`;
  }, 1000);

  // Exactly one role per device. Both sessions only in the explicit loopback
  // mode; a real caller never owns a receptionist (see peers.js).
  peers = buildPeerSet(role, UI);
  UI.diag();
  GG.onText = (text) => {
    if (GG.probeEat(text)) return;
    try { GG.flashPeer(JSON.parse(text).f); } catch (_) {}
    routeIncoming(peers, text);
  };
  UI.sessionLine("ggwave audible-fast ready · role " + role + " · press Start");
  if (role === "both") {
    // Loopback self-test only makes sense when both roles share one device.
    UI.sessionLine("mic self-test… playing a probe tone");
    const heard = await GG.probe();
    UI.sessionLine(heard
      ? "ggwave ready · mic hears this device ✓ — press Start"
      : "ggwave ready · self-test inconclusive — direct feed backs it up");
  }
}

window.addEventListener("DOMContentLoaded", () => {
  if (!role) { $("picker").hidden = false; return; }
  $("controls").hidden = false;
  $("rolebadge").textContent = "role: " + role;
  $("btnStart").onclick = async () => {
    $("btnStart").disabled = true;
    if (!(await boot())) { $("btnStart").disabled = false; return; }
    UI.mood("caller", "listening"); UI.mood("receptionist", "listening");
    if (role === "caller" || role === "both") {
      $("rolebadge").textContent =
        role === "both" ? "both roles · one device (loopback)" : "you are the caller 📞";
      await peers.caller.startCall();
    } else {
      $("rolebadge").textContent = "you are the receptionist 🏨 — listening…";
      peers.receptionist.startListening();
      UI.banner("Listening as receptionist — start the CALLER on the other device.");
      const heardAt = UI.frames;
      setTimeout(() => {
        if (UI.frames !== heardAt) return;
        const level = GG.micLevel();
        UI.banner(level < 0.01
          ? `Mic hears silence (level ${level.toFixed(3)}, ${GG.blocks} blocks) — check the mic is live (top right), raise the caller's volume, and make sure that page says 'you are the caller' (not 'both').`
          : `Mic hears sound (level ${level.toFixed(3)}) but no SAPHIR frame decoded — move the devices closer, mute background noise, keep both volumes up. Tones retry automatically.`);
        $("sessline").textContent += ` · mic level ${level.toFixed(3)} · ${GG.blocks} blocks · ${GG.decodes} frames`;
      }, 20000);
    }
  };
  const sess = () => (role === "receptionist" ? peers.receptionist : peers.caller);
  $("btnReplay").onclick = async () => {
    $("btnReplay").disabled = true;
    try { await sess().replayLast(); } finally { $("btnReplay").disabled = false; }
  };
  $("btnForge").onclick = async () => {
    $("btnForge").disabled = true;
    try { await sess().forgeLast(); } finally { $("btnForge").disabled = false; }
  };
  $("btnReset").onclick = () => location.reload();
});

function pick(r) { location.search = "?role=" + r; }

function toggleFullscreen() {
  const el = document.documentElement;
  if (!document.fullscreenElement) {
    (el.requestFullscreen || el.webkitRequestFullscreen || el.msRequestFullscreen || function(){}).call(el);
  } else {
    (document.exitFullscreen || document.webkitExitFullscreen || document.msExitFullscreen || function(){}).call(document);
  }
}

window.addEventListener("DOMContentLoaded", () => {
  const fsBtn = $("btnFullscreen");
  if (fsBtn) fsBtn.onclick = toggleFullscreen;
  document.addEventListener("fullscreenchange", () => {
    const b = $("btnFullscreen");
    if (!b) return;
    b.textContent = document.fullscreenElement ? "⛶ exit fullscreen" : "⛶ fullscreen";
  });
});
