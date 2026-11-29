"""Authenticated peer identity: TOFU pins, transcript binding, and SAS.

These tests are the regression guard for the impostor-responder break
demonstrated by ``evals/mitm.py``. They exercise real X25519 exchanges; nothing
is mocked.
"""
import pytest
from cryptography.exceptions import InvalidTag

from saphir.identity import Identity, IdentityMismatch, TrustStore
from saphir.link import LocalLink
from saphir.protocol import decode_envelope, encode_envelope
from saphir.resume import TicketStore
from saphir.session import HandshakeError, SaphirSession


def pair(a, b):
    link = LocalLink(a, b)
    link.handshake()
    return link


def manual_handshake(initiator, responder):
    welcome = responder.handle_hello(initiator.hello())
    key1 = initiator.handle_welcome(welcome)
    key2 = responder.handle_key1(key1)
    initiator.handle_key2(key2)


def test_authenticated_handshake_shares_sas_and_transacts():
    caller = SaphirSession("caller-ai", identity=Identity.generate(),
                           offers=("hotel.check",))
    responder = SaphirSession("hotel-bot", identity=Identity.generate(),
                              offers=("hotel.check", "hotel.book"))
    link = pair(caller, responder)

    assert caller.authenticated and responder.authenticated
    assert caller.sas is not None and caller.sas == responder.sas
    assert len(caller.sas) == 6 and caller.sas.isdigit()
    assert caller.peer_identity_pub == responder.identity.public_bytes
    assert responder.peer_identity_pub == caller.identity.public_bytes

    result = link.task("hotel.check", {"date": "261102", "room": "dbl"},
                       lambda t: {"ok": "1", "price": "120", "left": "3"})
    assert result["price"] == "120"


def test_hello_and_welcome_with_identity_fit_budget():
    caller = SaphirSession("caller-ai", identity=Identity.generate(),
                           offers=("hotel.check",), need="hotel.check")
    responder = SaphirSession("hotel-bot", identity=Identity.generate(),
                              offers=("hotel.check", "hotel.book"))
    hello = caller.hello()
    welcome = responder.handle_hello(hello)
    for env in (hello, welcome):
        raw = encode_envelope(env)
        assert len(raw) <= 200, f"{env.type} {len(raw)}B exceeds envelope cap"
        back, _ = decode_envelope(raw)
        assert back.type == env.type


def test_pinned_identity_blocks_impostor_responder():
    real = SaphirSession("hotel-bot", identity=Identity.generate())
    trust = TrustStore()
    trust.pin("hotel-bot", real.identity.public_bytes, verified=True)
    caller = SaphirSession("caller-ai", identity=Identity.generate(), trust=trust)

    impostor = SaphirSession("hotel-bot", identity=Identity.generate())
    welcome = impostor.handle_hello(caller.hello())
    with pytest.raises(IdentityMismatch):
        caller.handle_welcome(welcome)
    assert caller.keys is None


def test_pinned_identity_blocks_impostor_initiator():
    real_caller = SaphirSession("caller-ai", identity=Identity.generate())
    trust = TrustStore()
    trust.pin("caller-ai", real_caller.identity.public_bytes, verified=True)
    responder = SaphirSession("hotel-bot", identity=Identity.generate(), trust=trust)

    impostor = SaphirSession("caller-ai", identity=Identity.generate())
    with pytest.raises(IdentityMismatch):
        responder.handle_hello(impostor.hello())


def test_sas_exposes_mitm():
    """A relay runs two sessions; the two honest peers see different SAS."""
    caller = SaphirSession("caller-ai", identity=Identity.generate())
    responder = SaphirSession("hotel-bot", identity=Identity.generate())
    mitm_side_a = SaphirSession("relay", identity=Identity.generate())
    mitm_side_b = SaphirSession("relay", identity=Identity.generate())

    manual_handshake(caller, mitm_side_a)       # caller <-> relay
    manual_handshake(mitm_side_b, responder)    # relay <-> responder

    assert caller.sas is not None and responder.sas is not None
    assert caller.sas != responder.sas, "MITM must produce different SAS values"


def test_tofu_pins_and_upgrades_after_sas_confirmation():
    trust = TrustStore()
    caller = SaphirSession("caller-ai", identity=Identity.generate(), trust=trust)
    responder = SaphirSession("hotel-bot", identity=Identity.generate())
    pair(caller, responder)
    assert caller.identity_status == "new"
    assert trust.get("hotel-bot") == responder.identity.public_bytes

    caller.mark_peer_verified()
    assert caller.identity_status == "verified"
    assert trust.entries["hotel-bot"]["verified"] is True

    caller2 = SaphirSession("caller-ai", identity=Identity.generate(), trust=trust)
    responder2 = SaphirSession("hotel-bot", identity=responder.identity)
    pair(caller2, responder2)
    assert caller2.identity_status == "verified"


def test_trust_store_persists_to_disk(tmp_path):
    path = tmp_path / "trust.json"
    ident = Identity.generate()
    store = TrustStore(path=path)
    assert store.check("hotel-bot", ident.public_bytes) == "new"
    assert path.exists()

    reloaded = TrustStore(path=path)
    assert reloaded.check("hotel-bot", ident.public_bytes) == "known"
    assert reloaded.check("hotel-bot", Identity.generate().public_bytes) == "mismatch"


def test_legacy_sessions_remain_unauthenticated_but_functional():
    caller = SaphirSession("caller-ai")
    responder = SaphirSession("hotel-bot")
    link = pair(caller, responder)
    assert not caller.authenticated and not responder.authenticated
    assert caller.sas is None and responder.sas is None
    result = link.task("hotel.check", {"room": "dbl"},
                       lambda t: {"ok": "1", "price": "120"})
    assert result["ok"] == "1"


def test_identity_rotation_is_detected():
    trust = TrustStore()
    first = Identity.generate()
    trust.pin("hotel-bot", first.public_bytes, verified=True)
    assert trust.check("hotel-bot", first.public_bytes) == "verified"
    assert trust.check("hotel-bot", Identity.generate().public_bytes) == "mismatch"


def test_malformed_identity_key_aborts_the_handshake():
    """A peer cannot claim identity support and then ship a broken key.

    The old behavior silently fell back to an unauthenticated key schedule on
    one side, leaving a session where every frame failed to open for no visible
    reason. That is exactly the shape a downgrade attacker wants, so it now
    fails closed at the handshake.
    """
    caller = SaphirSession("caller-ai", identity=Identity.generate())
    responder = SaphirSession("hotel-bot", identity=Identity.generate())
    hello = caller.hello()
    hello.payload["idpub"] = b"short"
    with pytest.raises(HandshakeError):
        responder.handle_hello(hello)
    assert responder.keys is None
    assert responder.identity_status == "downgrade"


def test_identity_stripping_downgrade_is_rejected():
    """Attacker removes both `auth` and `idpub` to force legacy key agreement."""
    caller = SaphirSession("caller-ai", identity=Identity.generate())
    responder = SaphirSession("hotel-bot", identity=Identity.generate())
    hello = caller.hello()
    del hello.payload["auth"]
    del hello.payload["idpub"]
    welcome = responder.handle_hello(hello)  # looks legacy to the responder
    key1 = caller.handle_welcome(welcome)
    with pytest.raises(HandshakeError):
        responder.handle_key1(key1)  # one authenticated side, one not -> fail
    assert responder.authenticated is False
    assert responder.identity_status == "downgrade"


def test_transcript_tampering_breaks_key_agreement():
    """Substituting the WELCOME's DID (or key, nonce, caps) changes the keys."""
    caller = SaphirSession("caller-ai", identity=Identity.generate())
    responder = SaphirSession("hotel-bot", identity=Identity.generate())
    welcome = responder.handle_hello(caller.hello())
    welcome.payload["did"] = "did:key:zevil"  # relay rewrites identity
    key1 = caller.handle_welcome(welcome)
    key2 = responder.handle_key1(key1)
    caller.handle_key2(key2)
    assert caller.keys is not None and responder.keys is not None
    assert caller.keys.key != responder.keys.key
    env = caller.seal_task("hotel.check", {"room": "dbl"})
    with pytest.raises(InvalidTag):
        responder.open_task(env)


def test_sas_changes_when_any_transcript_field_changes():
    a = SaphirSession("caller-ai", identity=Identity.generate())
    b = SaphirSession("hotel-bot", identity=Identity.generate())
    b.handle_hello(a.hello())
    base = a._transcript_hash()
    a.peer_identity_pub = Identity.generate().public_bytes
    a._welcome_payload = dict(a._welcome_payload or {})
    a._hello_payload = dict(a._hello_payload)
    a._hello_payload["ts"] = (a._hello_payload.get("ts") or 0) + 1
    assert a._transcript_hash() != base


def test_cross_session_message_injection_is_rejected():
    """A TASK sealed in one session must not open in another (fresh keys)."""
    caller1 = SaphirSession("caller-ai", identity=Identity.generate())
    responder1 = SaphirSession("hotel-bot", identity=Identity.generate())
    pair(caller1, responder1)
    caller2 = SaphirSession("caller-ai", identity=Identity.generate())
    responder2 = SaphirSession("hotel-bot", identity=Identity.generate())
    pair(caller2, responder2)

    stolen = caller1.seal_task("hotel.book", {"room": "dbl", "nights": 9})
    with pytest.raises(InvalidTag):
        responder2.open_task(stolen)


def test_replayed_task_in_the_same_session_is_rejected():
    caller = SaphirSession("caller-ai", identity=Identity.generate())
    responder = SaphirSession("hotel-bot", identity=Identity.generate())
    pair(caller, responder)
    task = caller.seal_task("hotel.check", {"room": "dbl"})
    responder.open_task(task)
    with pytest.raises(HandshakeError, match="replay"):
        responder.open_task(task)


def test_low_order_ephemeral_key_is_rejected():
    caller = SaphirSession("caller-ai", identity=Identity.generate())
    responder = SaphirSession("hotel-bot", identity=Identity.generate())
    key1 = caller.handle_welcome(responder.handle_hello(caller.hello()))
    key1.payload["pub"] = b"\x00" * 32  # low-order point -> all-zero secret
    with pytest.raises(ValueError, match="invalid peer public key"):
        responder.handle_key1(key1)


def test_resumed_session_is_identity_bound_and_still_authenticated():
    sc, sr = TicketStore(), TicketStore()
    idc, idr = Identity.generate(), Identity.generate()
    a = SaphirSession("caller-ai", did="did:key:zc", store=sc, need="hotel.book",
                      identity=idc)
    b = SaphirSession("hotel-bot", did="did:key:zr", store=sr,
                      offers=("hotel.check", "hotel.book"), identity=idr)
    pair(a, b)
    assert a.auth_mode == b.auth_mode == "authenticated"

    a2 = SaphirSession("caller-ai", did="did:key:zc", store=sc, need="hotel.book",
                       identity=idc)
    b2 = SaphirSession("hotel-bot", did="did:key:zr", store=sr,
                       offers=("hotel.check", "hotel.book"), identity=idr)
    welcome = b2.handle_hello(a2.hello(peer_did="did:key:zr"))
    assert "resumed" in welcome.payload
    assert a2.handle_welcome(welcome) is None
    b2._install_if_resuming()  # responder installs pending keys on first use
    assert a2.keys.key == b2.keys.key
    assert a2.auth_mode == "resumed" and a2.authenticated
    got = b2.open_task(a2.seal_task("hotel.check", {"room": "dbl"}))
    assert got["intent"] == "hotel.check"


def test_resumption_ticket_is_bound_to_the_peer_identity_key():
    """A stolen ticket is not a bearer token for a fresh identity key."""
    sc, sr = TicketStore(), TicketStore()
    idc, idr = Identity.generate(), Identity.generate()
    a = SaphirSession("caller-ai", did="did:key:zc", store=sc, need="hotel.book",
                      identity=idc)
    b = SaphirSession("hotel-bot", did="did:key:zr", store=sr,
                      offers=("hotel.check", "hotel.book"), identity=idr)
    pair(a, b)
    assert sr.get("did:key:zc").peer_idpub == idc.public_bytes

    a2 = SaphirSession("caller-ai", did="did:key:zc", store=sc, need="hotel.book",
                       identity=idc)
    impostor = SaphirSession("hotel-bot", did="did:key:zr", store=sr,
                             offers=("hotel.check",), identity=Identity.generate())
    welcome = impostor.handle_hello(a2.hello(peer_did="did:key:zr"))
    with pytest.raises(IdentityMismatch, match="resumption ticket"):
        a2.handle_welcome(welcome)
    assert a2.keys is None


def test_responder_rejects_a_ticket_replayed_under_another_identity():
    sc, sr = TicketStore(), TicketStore()
    idc, idr = Identity.generate(), Identity.generate()
    a = SaphirSession("caller-ai", did="did:key:zc", store=sc, need="hotel.book",
                      identity=idc)
    b = SaphirSession("hotel-bot", did="did:key:zr", store=sr,
                      offers=("hotel.check", "hotel.book"), identity=idr)
    pair(a, b)

    # An attacker captured the caller's resumption ticket but has its own key.
    stolen_hello = a.hello(peer_did="did:key:zr")
    assert "resume" in stolen_hello.payload
    attacker = SaphirSession("caller-ai", did="did:key:zc", store=TicketStore(),
                             identity=Identity.generate())
    forged = attacker.hello(peer_did="did:key:zr")
    forged.payload["resume"] = stolen_hello.payload["resume"]
    forged.payload["cr"] = stolen_hello.payload["cr"]
    b2 = SaphirSession("hotel-bot", did="did:key:zr", store=sr,
                       offers=("hotel.check", "hotel.book"), identity=idr)
    with pytest.raises(IdentityMismatch, match="resumption ticket"):
        b2.handle_hello(forged)


def test_security_summary_exposes_no_secrets():
    caller = SaphirSession("caller-ai", identity=Identity.generate())
    responder = SaphirSession("hotel-bot", identity=Identity.generate())
    pair(caller, responder)
    summary = caller.security_summary()
    assert summary["authenticated"] and summary["peer_fingerprint"]
    assert summary["sas"] == responder.sas
    assert "key" not in " ".join(summary)
    assert caller.identity.private_bytes().hex() not in repr(summary)
