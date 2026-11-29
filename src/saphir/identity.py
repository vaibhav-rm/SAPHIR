"""Peer identity: static X25519 keys, TOFU trust store, and SAS.

The v0.1 handshake only proved possession of an *ephemeral* key, so an
impostor responder could run its own handshake and read tasks (see
``evals/mitm.py``). This module adds an authenticated layer without changing
the session crypto:

- each deployment owns a long-lived X25519 identity keypair;
- HELLO/WELCOME carry the static public key;
- the session key is derived from three DH values: ephemeral-ephemeral,
  our-static/peer-ephemeral, and our-ephemeral/peer-static;
- the transcript (both DIDs, both static keys, both nonces, capability data)
  is the HKDF salt, so any substitution changes the keys;
- both peers can display a 6-digit SAS derived from the same material. A
  first-contact MITM runs two different key exchanges and therefore shows two
  different SAS values;
- a TOFU store pins a peer's static key under its stable agent id. A later
  handshake with a different key raises ``IdentityMismatch``.

This is TOFU + SAS, not a PKI. It does not provide certificate revocation or
post-compromise security; those remain documented open work.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey


class IdentityMismatch(Exception):
    """The peer presented a static key different from the pinned one."""


@dataclass
class Identity:
    private: X25519PrivateKey
    public_bytes: bytes

    @classmethod
    def generate(cls) -> "Identity":
        priv = X25519PrivateKey.generate()
        return cls(priv, priv.public_key().public_bytes_raw())

    @classmethod
    def from_private_bytes(cls, raw: bytes) -> "Identity":
        priv = X25519PrivateKey.from_private_bytes(raw)
        return cls(priv, priv.public_key().public_bytes_raw())

    def private_bytes(self) -> bytes:
        return self.private.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )

    def fingerprint(self) -> str:
        """Short stable label for UI/logs (not a secret)."""
        import hashlib
        return hashlib.sha256(self.public_bytes).hexdigest()[:12]

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(self.private_bytes())
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass

    @classmethod
    def load(cls, path: str | Path) -> "Identity":
        return cls.from_private_bytes(Path(path).read_bytes())

    @classmethod
    def load_or_create(cls, path: str | Path) -> "Identity":
        p = Path(path)
        if p.exists():
            return cls.load(p)
        ident = cls.generate()
        ident.save(p)
        return ident


@dataclass
class TrustStore:
    """Trust-on-first-use pins, optionally persisted as JSON.

    ``check`` returns ``"new"`` (pinned now, unverified), ``"known"`` (pinned,
    unverified), ``"verified"`` (SAS confirmed by a human), or ``"mismatch"``.
    A mismatch is fatal for the handshake.
    """
    path: str | Path | None = None
    auto_pin: bool = True
    entries: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.path is not None and Path(self.path).exists():
            try:
                self.entries = json.loads(Path(self.path).read_text())
            except (OSError, ValueError):
                self.entries = {}

    def check(self, peer: str, public_bytes: bytes) -> str:
        rec = self.entries.get(peer)
        pub = bytes(public_bytes).hex()
        if rec is None:
            if not self.auto_pin:
                return "unknown"
            self.entries[peer] = {"pub": pub, "verified": False,
                                  "first_seen": time.time()}
            self._save()
            return "new"
        if rec.get("pub") != pub:
            return "mismatch"
        return "verified" if rec.get("verified") else "known"

    def mark_verified(self, peer: str) -> None:
        rec = self.entries.get(peer)
        if rec is not None:
            rec["verified"] = True
            rec["verified_at"] = time.time()
            self._save()

    def pin(self, peer: str, public_bytes: bytes, verified: bool = False) -> None:
        self.entries[peer] = {"pub": bytes(public_bytes).hex(),
                              "verified": verified, "first_seen": time.time()}
        self._save()

    def get(self, peer: str) -> bytes | None:
        rec = self.entries.get(peer)
        return bytes.fromhex(rec["pub"]) if rec else None

    def _save(self) -> None:
        if self.path is None:
            return
        p = Path(self.path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.entries, indent=2, sort_keys=True))
