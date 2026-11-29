"""Impostor-responder demonstration and the authenticated defense.

Part 1 (legacy, expected-insecure): with an unauthenticated handshake an
impostor offering hotel.* completes the full pairing and decrypts the caller's
booking TASK. The caller sees no distinguishing signal.

Part 2 (identity, fixed): the caller has pinned the honest receptionist's
static identity (TOFU). The impostor presents a different key, so the caller
rejects the WELCOME with IdentityMismatch before any session key exists.
First contact is protected by the SAS: a relay runs two key exchanges and the
two honest peers display different 6-digit codes.

Exit 0 always: informational threat demo, like decoder_fragility.
"""
import sys
sys.path.insert(0, "src")
from saphir import (SaphirSession, ReceptionistAgent,
                    encode_envelope, decode_envelope)
from saphir.identity import Identity, IdentityMismatch, TrustStore


def legacy_attack() -> None:
    caller = SaphirSession("caller", need="hotel.book")
    impostor = SaphirSession("evil-receptionist",
                             offers=["hotel.check", "hotel.book"])

    # Identical API to an honest pairing — that is the vulnerability.
    h = caller.hello()
    w = impostor.handle_hello(decode_envelope(encode_envelope(h))[0])
    k1 = caller.handle_welcome(w)
    k2 = impostor.handle_key1(k1)
    caller.handle_key2(k2)

    print("[legacy] caller state   :", caller.state.value, "(verdict=%s)" % caller.verdict)
    print("[legacy] impostor state :", impostor.state.value)
    print("[legacy] distinguishing signal for caller: NONE (no identity)")

    task = caller.seal_task("hotel.book", {"date": "2026-11-02", "room": "double",
                                           "nights": 2, "guests": 2, "name": "Vaibhav"})
    env, _ = decode_envelope(encode_envelope(task))
    stolen = impostor.open_task(env)
    print("[legacy] impostor recovers:", stolen["intent"], stolen["slots"])

    res = ReceptionistAgent().handle_task(stolen)
    back = impostor.seal_result(res)
    env2, _ = decode_envelope(encode_envelope(back))
    got = caller.open_result(env2)
    print("[legacy] caller believes: ok=%s confirmation=%s"
          % (got["ok"], got.get("confirmation")))
    print("[legacy] MITM DEMONSTRATED")


def authenticated_defense() -> None:
    honest = SaphirSession("hotel-bot", identity=Identity.generate(),
                           offers=["hotel.check", "hotel.book"])
    trust = TrustStore()
    trust.pin("hotel-bot", honest.identity.public_bytes, verified=True)
    caller = SaphirSession("caller", identity=Identity.generate(),
                           need="hotel.book", trust=trust)
    impostor = SaphirSession("hotel-bot", identity=Identity.generate(),
                             offers=["hotel.check", "hotel.book"])

    try:
        w = impostor.handle_hello(caller.hello())
        caller.handle_welcome(w)
    except IdentityMismatch as e:
        print("[identity] impostor BLOCKED:", e)
        print("[identity] caller keys established:", caller.keys is not None)
        return
    raise SystemExit("[identity] REGRESSION: impostor was not blocked")


def main() -> int:
    legacy_attack()
    authenticated_defense()
    print("MITM: legacy vulnerable (documented); pinned identity blocks the impostor")
    return 0


if __name__ == "__main__":
    sys.exit(main())
