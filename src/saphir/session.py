"""SAPHIR pairing state machine: HELLO -> WELCOME -> KEY1 -> KEY2 -> TASK* -> BYE.

Each side owns a SaphirSession. Frames are exchanged over a pair of Channels
(a_to_b, b_to_a) or a single shared InMemoryChannel in tests.
"""
from __future__ import annotations
import hashlib
import os
import time
from dataclasses import dataclass, field
from enum import Enum

import cbor2

from .protocol import Envelope, MsgType, MAX_MSG_BYTES
from .crypto import (EphemeralKeypair, SessionKeys, derive_authenticated,
                     derive_session_keys)


class SessionState(str, Enum):
    IDLE = "IDLE"
    HELLO_SENT = "HELLO_SENT"
    KEY_SENT = "KEY_SENT"
    RESUMING = "RESUMING"      # keys derived, awaiting first successful open
    ESTABLISHED = "ESTABLISHED"
    CLOSED = "CLOSED"


class HandshakeError(Exception):
    pass


# Advertised in HELLO/WELCOME when the sender carries a static identity key.
# Peers use it to tell "legacy peer without identity support" (omit idpub and
# this marker) from "identity-capable peer that stripped idpub" (downgrade).
AUTH_MARKER = 1


@dataclass
class PeerInfo:
    agent_id: str = ""
    did: str = ""
    codecs: list = field(default_factory=list)


def _fresh_did(agent_id: str) -> str:
    return f"did:key:z{os.urandom(4).hex()}"


class SaphirSession:
    def __init__(self, agent_id: str, did: str | None = None,
                 offers=(), need: str | None = None, store=None,
                 max_skew_s: float = 300, guard=None,
                 identity=None, trust=None):
        from .caps import offered_bitmask, BloomFilter
        self.agent_id = agent_id
        self.identity = identity          # Identity | None (static X25519)
        self.trust = trust                # TrustStore | None (TOFU pins)
        self.peer_identity_pub: bytes | None = None
        self.identity_status = "unauthenticated"
        self.authenticated = False
        self.auth_mode = "legacy"        # legacy | authenticated | resumed
        self.peer_auth_capable = False
        self.sas: str | None = None       # short authentication string
        self._hello_payload = None
        self._welcome_payload = None
        self._hello_nonce = None
        self._welcome_nonce = None
        self._hello_sender = None
        self._welcome_sender = None
        self.did = did or _fresh_did(agent_id)
        self.offers = tuple(offers)
        self.need = need
        self.have_mask = offered_bitmask(self.offers)
        self.bloom = BloomFilter()
        for it in self.offers:
            self.bloom.add(it)
        self.verdict = None      # caller's view of responder's WELCOME verdict
        self.peer_need = None    # responder's view of caller's need
        self.store = store       # TicketStore or None (explicit opt-in)
        self.max_skew_s = max_skew_s  # HELLO freshness window (±s); None disables
        self.guard = guard       # HandshakeGuard or None (responder-side flood gate)
        self._cr = None          # our client_random for the current resumption
        self._resumed_keys = None  # pending keys until first successful open
        self.state = SessionState.IDLE
        self.seq = 0
        self.peer = PeerInfo()
        self._kp = EphemeralKeypair.generate()
        self._peer_pub: bytes | None = None
        self.keys: SessionKeys | None = None
        self._seen_seq: set[int] = set()
        self.selected_codec = "saphir-cbor-v1"

    # ---- handshake initiators ----
    def hello(self, peer_did: str | None = None) -> Envelope:
        from .protocol import build_hello
        from .caps import INTENT_IDS
        from .resume import ticket_id
        # Fresh handshake: forget the previous peer's authentication state.
        self.peer_identity_pub = None
        self.identity_status = "unauthenticated"
        self.authenticated = False
        self.auth_mode = "legacy"
        self.peer_auth_capable = False
        self.sas = None
        self._welcome_payload = None
        self._welcome_nonce = None
        self._welcome_sender = None
        env = build_hello(self.agent_id, self.did, self.seq)
        if self.identity is not None:
            env.payload["idpub"] = self.identity.public_bytes
            env.payload["auth"] = AUTH_MARKER
        if self.need:  # int id if registered, else the raw string (open vocab)
            env.payload["need"] = INTENT_IDS.get(self.need, self.need)
        if self.have_mask:  # omit empties: absence == none offered
            env.payload["have"] = self.have_mask
            if any(self.bloom.bits):
                env.payload["bloom"] = self.bloom.wire()
        if peer_did and self.store is not None:
            t = self.store.get(peer_did)
            if t is not None:
                from .resume import ticket_id
                self._cr = os.urandom(8)
                env.payload["resume"] = ticket_id(t.psk)
                env.payload["cr"] = self._cr
        self._hello_payload = dict(env.payload)
        self._hello_nonce = env.nonce
        self._hello_sender = env.sender
        self.seq += 1
        self.state = SessionState.HELLO_SENT
        return env

    def handle_hello(self, env: Envelope) -> Envelope:
        from .protocol import normalize_codecs
        from .caps import INTENT_NAMES, match
        from .guard import is_fresh
        p = env.payload
        if not isinstance(p, dict) or "did" not in p:
            raise HandshakeError("malformed HELLO")
        if self.guard is not None and not self.guard.allow(env.sender):
            raise HandshakeError("hello rate-limited: back off")
        if self.max_skew_s is not None and "ts" in p:
            try:
                if not is_fresh(p["ts"], self.max_skew_s):
                    raise HandshakeError("stale HELLO: ts outside freshness window")
            except (TypeError, ValueError):
                raise HandshakeError("malformed HELLO ts")
        self.peer = PeerInfo(agent_id=p.get("agent_id", env.sender), did=p["did"],
                             codecs=normalize_codecs(p.get("codec", p.get("codecs", []))))
        self._hello_payload = dict(p)
        self._hello_nonce = env.nonce
        self._hello_sender = env.sender
        self._record_peer_identity(env.sender, p)
        raw_need = p.get("need", 0)
        self.peer_need = INTENT_NAMES.get(raw_need, raw_need) if raw_need else None
        verdict = match(self.peer_need, self.have_mask, self.bloom) if self.peer_need else "exact"
        code = {"exact": 2, "maybe": 1, "no": 0}[verdict]
        # Abbreviated path: known ticket for this peer DID?
        if (self.store is not None and isinstance(p.get("resume"), bytes)
                and isinstance(p.get("cr"), bytes)):
            from .resume import ticket_id, resumed_keys
            t = self.store.get(p["did"])
            if t is not None and ticket_id(t.psk) == bytes(p["resume"]):
                self._check_ticket_identity(t)
                sr = os.urandom(8)
                self.state = SessionState.RESUMING
                self.store.use(p["did"])
                nonce = os.urandom(8)
                payload = {"did": self.did, "sel": 1,
                           "resumed": bytes(p["resume"]), "sr": sr,
                           "for": p.get("need", 0), "match": code,
                           "ts": int(time.time())}
                if self.identity is not None:
                    payload["idpub"] = self.identity.public_bytes
                    payload["auth"] = AUTH_MARKER
                self._welcome_payload = dict(payload)
                self._welcome_nonce = nonce
                self._welcome_sender = self.agent_id
                # Bind the resumed keys to the full handshake transcript.
                self._resumed_keys = resumed_keys(
                    t.psk, bytes(p["cr"]), sr, self._transcript_hash())
                return Envelope(type=MsgType.WELCOME, seq=self.seq, sender=self.agent_id,
                                nonce=nonce, payload=payload)
        # answer WELCOME (echo our did + selected codec + capability verdict)
        self.state = SessionState.HELLO_SENT
        code = {"exact": 2, "maybe": 1, "no": 0}[verdict]
        nonce = os.urandom(16)
        payload = {"did": self.did, "sel": 1, "modes": 3,
                   "for": p.get("need", 0), "match": code,
                   "ts": int(time.time())}
        if self.identity is not None:
            payload["idpub"] = self.identity.public_bytes
            payload["auth"] = AUTH_MARKER
        self._welcome_payload = dict(payload)
        self._welcome_nonce = nonce
        self._welcome_sender = self.agent_id
        return Envelope(type=MsgType.WELCOME, seq=self.seq, sender=self.agent_id,
                        nonce=nonce, payload=payload)

    def handle_welcome(self, env: Envelope) -> Envelope:
        from .protocol import normalize_selected
        from .resume import ticket_id, resumed_keys
        p = env.payload
        self._welcome_payload = dict(p)
        self._welcome_nonce = env.nonce
        self._welcome_sender = env.sender
        self.peer = Peerinfo_fix(p)
        if not self.peer.agent_id:
            self.peer.agent_id = env.sender
        self._record_peer_identity(env.sender, p)
        self.selected_codec = normalize_selected(p.get("sel", p.get("selected")),
                                                 self.selected_codec)
        self.verdict = {2: "exact", 1: "maybe", 0: "no"}.get(p.get("match", 2), "exact")
        # Abbreviated path: responder echoed our ticket with fresh sr?
        if (self.store is not None and self._cr is not None
                and isinstance(p.get("resumed"), bytes) and isinstance(p.get("sr"), bytes)):
            t = self.store.get(p.get("did", ""))
            if t is not None and ticket_id(t.psk) == bytes(p["resumed"]):
                self._check_ticket_identity(t)
                self.keys = resumed_keys(t.psk, bytes(self._cr), bytes(p["sr"]),
                                         self._transcript_hash())
                self.state = SessionState.ESTABLISHED
                self.store.use(p.get("did", ""))
                self._cr = None
                self.sas = self._resumed_sas()
                # The ticket was minted in an earlier (optionally authenticated)
                # session and the keys are transcript-bound, so both sides can
                # agree on who the peer is. Without identity keys this is the
                # legacy bearer-ticket path: resumption, not authentication.
                self.auth_mode = "resumed"
                self.authenticated = bool(self.identity is not None
                                          and self.peer_identity_pub is not None)
                return None  # no KEY1 needed
        key1 = Envelope(type=MsgType.KEY1, seq=self.seq, sender=self.agent_id,
                        nonce=os.urandom(16), payload={"pub": self._kp.pub_bytes})
        self.seq += 1
        self.state = SessionState.KEY_SENT
        return key1

    def handle_key1(self, env: Envelope) -> Envelope:
        from .crypto import exchange
        from .resume import ticket_from_shared
        peer_pub = bytes(env.payload["pub"])
        shared = exchange(self._kp, peer_pub)
        self.keys = self._derive_keys(peer_pub)
        if self.store is not None and self.peer.did:
            psk, _ = ticket_from_shared(shared)
            self.store.put(self.peer.did, psk, self.peer_identity_pub)
        self.state = SessionState.ESTABLISHED
        key2 = Envelope(type=MsgType.KEY2, seq=self.seq, sender=self.agent_id,
                        nonce=os.urandom(16), payload={"pub": self._kp.pub_bytes})
        self.seq += 1
        return key2

    def handle_key2(self, env: Envelope):
        from .crypto import exchange
        from .resume import ticket_from_shared
        peer_pub = bytes(env.payload["pub"])
        shared = exchange(self._kp, peer_pub)
        self.keys = self._derive_keys(peer_pub)
        if self.store is not None and self.peer.did:
            psk, _ = ticket_from_shared(shared)
            self.store.put(self.peer.did, psk, self.peer_identity_pub)
        self.state = SessionState.ESTABLISHED
        return None

    # ---- authenticated identity helpers ----
    def _peer_key(self, sender: str = "") -> str:
        """Single stable name for pinning: agent id, falling back to sender."""
        return self.peer.agent_id or sender

    def _record_peer_identity(self, sender: str, payload: dict) -> None:
        raw = payload.get("idpub")
        advertised = payload.get("auth") == AUTH_MARKER
        valid = isinstance(raw, (bytes, bytearray)) and len(raw) == 32
        if advertised and not valid:
            # A peer that claims identity support but ships no usable key is
            # either broken or attempting an identity-stripping downgrade.
            self.identity_status = "downgrade"
            raise HandshakeError(
                "peer advertised an identity key but sent none (downgrade attempt)")
        self.peer_auth_capable = advertised
        self.peer_identity_pub = bytes(raw) if valid else None
        if self.peer_identity_pub is None:
            self.identity_status = "unauthenticated"
            self.authenticated = False
            self.auth_mode = "legacy"
            return
        if self.trust is not None:
            status = self.trust.check(self._peer_key(sender), self.peer_identity_pub)
            if status == "mismatch":
                from .identity import IdentityMismatch
                raise IdentityMismatch(
                    f"peer identity changed for {self._peer_key(sender)}")
            self.identity_status = status
        else:
            self.identity_status = "unverified"

    def _transcript_hash(self) -> bytes:
        h = self._hello_payload or {}
        w = self._welcome_payload or {}
        doc = {
            "h": {"s": self._hello_sender, "did": h.get("did"),
                  "idpub": h.get("idpub"), "auth": h.get("auth", 0),
                  "n": self._hello_nonce,
                  "ts": h.get("ts"), "need": h.get("need", 0),
                  "have": h.get("have", 0), "bloom": h.get("bloom"),
                  "resume": h.get("resume"), "cr": h.get("cr")},
            "w": {"s": self._welcome_sender, "did": w.get("did"),
                  "idpub": w.get("idpub"), "auth": w.get("auth", 0),
                  "n": self._welcome_nonce,
                  "ts": w.get("ts"), "sel": w.get("sel"),
                  "for": w.get("for", 0), "match": w.get("match", 0),
                  "resumed": w.get("resumed"), "sr": w.get("sr")},
        }
        return hashlib.sha256(cbor2.dumps(doc, canonical=True)).digest()

    def _derive_keys(self, peer_eph_pub: bytes) -> SessionKeys:
        mine = self.identity is not None
        theirs = self.peer_identity_pub is not None
        if mine and theirs:
            keys, sas = derive_authenticated(
                self._kp.priv, peer_eph_pub, self.identity.private,
                self.peer_identity_pub, self._transcript_hash())
            self.sas = sas
            self.authenticated = True
            self.auth_mode = "authenticated"
            return keys
        if mine != theirs:
            # One side derived authenticated keys and the other did not: the
            # two key schedules cannot agree. Failing loudly beats a session
            # where every frame fails to open for no visible reason.
            self.sas = None
            self.authenticated = False
            self.identity_status = "downgrade"
            raise HandshakeError(
                "identity mismatch: one peer has a static identity, the other does not")
        from .crypto import exchange, keys_from_shared
        self.sas = None
        self.authenticated = False
        self.auth_mode = "legacy"
        return keys_from_shared(exchange(self._kp, peer_eph_pub))

    def _check_ticket_identity(self, ticket) -> None:
        """A resumption ticket is only valid for the key it was minted with.

        Without this check a stolen ticket is a bearer token: anyone holding it
        could resume under a freshly generated identity key. Raising (instead of
        silently falling back) makes identity rotation a visible event rather
        than a quietly different peer.
        """
        bound = getattr(ticket, "peer_idpub", None)
        if bound is None or self.peer_identity_pub is None:
            return  # legacy ticket / legacy peer: no identity to compare
        if bytes(bound) != self.peer_identity_pub:
            from .identity import IdentityMismatch
            self.identity_status = "mismatch"
            raise IdentityMismatch(
                "resumption ticket is bound to a different peer identity")

    def _resumed_sas(self) -> str | None:
        if self.keys is None:
            return None
        raw = hashlib.sha256(self.keys.key + self._transcript_hash()).digest()
        return f"{int.from_bytes(raw[:4], 'big') % 1_000_000:06d}"

    def mark_peer_verified(self) -> None:
        """A human compared the SAS and confirms this peer's identity.

        Persists the upgrade in the trust store when one is configured; a
        session without a store still records the confirmation for its
        lifetime.
        """
        if self.peer_identity_pub is None:
            raise HandshakeError("no peer identity to confirm")
        self.identity_status = "verified"
        if self.trust is not None:
            self.trust.mark_verified(self._peer_key())

    def peer_fingerprint(self) -> str | None:
        """Short public label for the peer's static key (safe to display)."""
        if self.peer_identity_pub is None:
            return None
        return hashlib.sha256(self.peer_identity_pub).hexdigest()[:12]

    def security_summary(self) -> dict:
        """Non-secret authentication facts, for UI/logs."""
        return {
            "authenticated": self.authenticated,
            "auth_mode": self.auth_mode,
            "identity_status": self.identity_status,
            "peer_fingerprint": self.peer_fingerprint(),
            "sas": self.sas,
        }

    # ---- secure messaging ----
    def _install_if_resuming(self):
        # Establishment completes on first use: safe to send with pending keys
        # (worst case the peer cannot read), verified on first open.
        if self.state == SessionState.RESUMING and self._resumed_keys is not None:
            self.keys = self._resumed_keys
            self._resumed_keys = None
            self.state = SessionState.ESTABLISHED

    def seal_task(self, intent: str, slots: dict, ontology: str = "saphir-hotel-v1") -> Envelope:
        self._install_if_resuming()
        if self.state != SessionState.ESTABLISHED or self.keys is None:
            raise HandshakeError("session not established")
        from .codec import compact_task
        pt = cbor2.dumps(compact_task(intent, slots, ontology))
        nonce, ct = self.keys.seal(pt, aad=self.agent_id.encode())
        env = Envelope(type=MsgType.TASK, seq=self.seq, sender=self.agent_id,
                       nonce=nonce, payload=ct)
        self.seq += 1
        return env

    def open_task(self, env: Envelope) -> dict:
        self._install_if_resuming()
        if self.state != SessionState.ESTABLISHED or self.keys is None:
            raise HandshakeError("session not established")
        if env.seq in self._seen_seq:
            raise HandshakeError(f"replay: seq {env.seq} reused")
        self._seen_seq.add(env.seq)
        pt = self.keys.open(bytes(env.nonce), bytes(env.payload), aad=env.sender.encode())
        from .codec import expand_task
        return expand_task(cbor2.loads(pt))

    def seal_result(self, result: dict) -> Envelope:
        self._install_if_resuming()
        if self.state != SessionState.ESTABLISHED or self.keys is None:
            raise HandshakeError("session not established")
        pt = cbor2.dumps(result)
        nonce, ct = self.keys.seal(pt, aad=self.agent_id.encode())
        env = Envelope(type=MsgType.RESULT, seq=self.seq, sender=self.agent_id,
                       nonce=nonce, payload=ct)
        self.seq += 1
        return env

    def open_result(self, env: Envelope) -> dict:
        return self.open_task(env)  # same AEAD path

    def refuse(self, intent: str) -> Envelope:
        """Polite decline for a TASK nobody offered: plaintext ERROR frame."""
        env = Envelope(type=MsgType.ERROR, seq=self.seq, sender=self.agent_id,
                       nonce=os.urandom(12),
                       payload={"code": "no-capability", "want": intent})
        self.seq += 1
        return env

    def close(self) -> Envelope:
        """Graceful teardown: plaintext BYE, session moves to CLOSED."""
        env = Envelope(type=MsgType.BYE, seq=self.seq, sender=self.agent_id,
                       nonce=os.urandom(8), payload={"bye": True})
        self.seq += 1
        self.state = SessionState.CLOSED
        return env

    def handle_bye(self, env: Envelope) -> None:
        """Peer-initiated teardown: any well-formed BYE closes the session."""
        if env.type != MsgType.BYE:
            raise HandshakeError("not a BYE frame")
        self.state = SessionState.CLOSED
        return None


def Peerinfo_fix(p: dict) -> PeerInfo:
    from .protocol import normalize_codecs
    return PeerInfo(agent_id=p.get("agent_id", ""), did=p.get("did", ""),
                    codecs=normalize_codecs(p.get("codec", p.get("codecs", []))))
