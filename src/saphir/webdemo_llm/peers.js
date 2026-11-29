/* Peer-set construction: one device, one role.
 *
 * A caller device must NOT instantiate a receptionist session (and vice
 * versa). The original demo always created both and routed every decoded
 * frame to both, so a caller could hear its own HELLO through its speaker and
 * let the shadow receptionist answer it locally — the caller "completed" the
 * exchange while the real remote receptionist never joined.
 *
 * The only place both sessions coexist is the explicitly-labelled loopback
 * mode (?role=both), and even there the two sessions talk only through the
 * real speaker→microphone path. There is no in-process peer feed: a shortcut
 * like that let a caller "complete" while the remote device never joined.
 */
"use strict";

function buildPeerSet(role, ui) {
  if (role !== "caller" && role !== "receptionist" && role !== "both")
    throw new Error("unknown role: " + role);
  const set = { role, caller: null, receptionist: null, active: [] };
  if (role === "caller" || role === "both") set.caller = new SaphSession("caller", ui);
  if (role === "receptionist" || role === "both") set.receptionist = new SaphSession("receptionist", ui);
  set.active = [set.caller, set.receptionist].filter(Boolean);
  return set;
}

/* Route a decoded acoustic frame to this device's real role only. */
function routeIncoming(set, text, direct = false, via = null) {
  for (const sess of set.active) {
    try { sess.onAir(text, direct, via); } catch (e) { console.error("[saphir] onAir", e); }
  }
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { buildPeerSet, routeIncoming };
}
