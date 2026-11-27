"""Authentication: password hashing, signed session cookies and the people who can sign in.

Staff (controllers, task queues, technicians) sign in with email + password against the `users` table;
their role and station come from the linked `staff` row. Travellers sign in like an airline "manage
booking": booking reference + surname. Sessions are stateless HMAC-signed cookies (httpOnly).
No third-party dependency: scrypt and HMAC come from the standard library.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import asdict, dataclass
from typing import Literal, Optional

COOKIE = "arjuna_session"

# Task queues people can work in (matches PlanAction.assignee_role values).
STAFF_ROLES: dict[str, str] = {
    "maintenance_control": "Maintenance control", "crew_scheduling": "Crew scheduling",
    "hub_control": "Hub control", "ops_control": "Ops control", "ground_transport": "Coach coordinator",
    "partner_desk": "Partner desk", "rail_liaison": "Rail liaison", "customer_service": "Customer service",
}

Kind = Literal["controller", "staff", "technician", "traveller"]


@dataclass
class Principal:
    kind: Kind
    name: str
    user_id: Optional[int] = None        # users.id (staff kinds)
    staff_id: Optional[str] = None       # staff.id
    email: Optional[str] = None
    role: Optional[str] = None           # staff role (queue)
    station: Optional[str] = None        # station code; None = network-wide queue
    passenger_id: Optional[str] = None   # travellers
    exp: int = 0

    def public(self) -> dict:
        d = asdict(self)
        d.pop("exp", None)
        d.pop("user_id", None)
        return d


def kind_for_role(role: str) -> Kind:
    if role == "controller":
        return "controller"
    if role == "technician":
        return "technician"
    return "staff"


# ---------------------------------------------------------------------------- passwords
_N, _R, _P = 2 ** 14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: Optional[str]) -> bool:
    if not stored or not stored.startswith("scrypt$"):
        return False
    try:
        _, n, r, p, salt, want = stored.split("$")
        dk = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk.hex(), want)


# ---------------------------------------------------------------------------- session tokens
def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class SessionSigner:
    def __init__(self, secret: Optional[str], hours: int) -> None:
        self.generated = not secret
        self._key = (secret or secrets.token_urlsafe(48)).encode()
        self.ttl = hours * 3600

    def issue(self, p: Principal) -> str:
        p.exp = int(time.time()) + self.ttl
        body = _b64(json.dumps(asdict(p), separators=(",", ":")).encode())
        sig = _b64(hmac.new(self._key, body.encode(), hashlib.sha256).digest())
        return f"{body}.{sig}"

    def read(self, token: Optional[str]) -> Optional[Principal]:
        if not token or "." not in token:
            return None
        body, sig = token.rsplit(".", 1)
        want = _b64(hmac.new(self._key, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, want):
            return None
        try:
            p = Principal(**json.loads(_unb64(body)))
        except (ValueError, TypeError):
            return None
        return p if p.exp > time.time() else None


# ---------------------------------------------------------------------------- demo accounts
def demo_accounts(stations: list[str]) -> list[dict]:
    """Seeded sign-ins for the demo: one controller, one technician, one per task queue."""
    out = [
        {"email": "controller@demo.local", "name": "Duty controller", "role": "controller", "station": "LON",
         "staff_id": "STF-CONTROLLER"},
        {"email": "technician@demo.local", "name": "Field technician", "role": "technician", "station": "LON",
         "staff_id": "STF-TECHNICIAN"},
    ]
    for role, label in STAFF_ROLES.items():
        for st in [*stations, None]:
            code = st or "NET"
            out.append({"email": f"{role}.{code.lower()}@demo.local",
                        "name": f"{label} · {st or 'Network'}", "role": role, "station": st,
                        "staff_id": f"STF-{role.upper().replace('_', '-')}-{code}"})
    return out
