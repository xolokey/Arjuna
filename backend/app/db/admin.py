"""One-off database administration for the Supabase `public` schema.

    .venv/bin/python -m app.db.admin migrate              # additive schema changes (migrations_public/*.sql)
    .venv/bin/python -m app.db.admin hash-passwords       # store scrypt hashes instead of plain-text passwords
    .venv/bin/python -m app.db.admin top-up               # generated travellers for booked seats with no booking
    .venv/bin/python -m app.db.admin clear-demo-passwords # remove the plain-text demo_password values
    .venv/bin/python -m app.db.admin status               # what is applied / outstanding

Uses DATABASE_URL from backend/.env (or the environment). Every command is idempotent and runs in a transaction.
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import psycopg

from ..auth import hash_password
from ..config import get_settings

MIGRATIONS = Path(__file__).resolve().parent / "migrations_public"
GENERATED_DOMAIN = "generated.example"

FIRST = ["Amelia", "Oliver", "Isla", "George", "Ava", "Noah", "Mia", "Arthur", "Freya", "Leo", "Ella", "Oscar",
         "Grace", "Harry", "Sophie", "Jack", "Lily", "Charlie", "Emily", "Thomas", "Aarav", "Diya", "Priya", "Rohan",
         "Lucia", "Mateo", "Sofia", "Hugo", "Chloe", "Lea", "Lukas", "Emma", "Finn", "Hannah", "Zara", "Yusuf"]
LAST = ["Smith", "Jones", "Taylor", "Brown", "Williams", "Wilson", "Johnson", "Davies", "Patel", "Wright", "Walker",
        "Evans", "Thomas", "Roberts", "Khan", "Shah", "Garcia", "Martinez", "Dubois", "Moreau", "Muller", "Schmidt",
        "Murray", "Campbell", "Stewart", "Hughes", "Clarke", "Hall", "Wood", "Turner", "Kaur", "Singh"]
LANG = [("en", 70), ("es", 8), ("fr", 7), ("de", 7), ("hi", 8)]
CHANNEL = [("sms", 45), ("email", 30), ("push", 25)]
TIER = [("standard", 88), ("priority", 5), ("vip", 3), ("special_assistance", 4)]


def connect() -> psycopg.Connection:
    url = get_settings().database_url
    if not url:
        sys.exit("DATABASE_URL is not set")
    return psycopg.connect(url, connect_timeout=15)


def statements(sql: str) -> list[str]:
    lines = [ln for ln in sql.splitlines() if not ln.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def migrate(c: psycopg.Connection) -> None:
    with c.transaction():
        for f in sorted(MIGRATIONS.glob("*.sql")):
            for st in statements(f.read_text()):
                c.execute(st)
            print(f"applied {f.name}")


def hash_passwords(c: psycopg.Connection) -> None:
    rows = c.execute("SELECT id, COALESCE(demo_password, password_hash) FROM users "
                     "WHERE (password_hash IS NULL OR password_hash NOT LIKE 'scrypt$%') "
                     "AND COALESCE(demo_password, password_hash) IS NOT NULL").fetchall()
    with c.transaction():
        for uid, pw in rows:
            c.execute("UPDATE users SET password_hash=%s WHERE id=%s", (hash_password(pw), uid))   # own salt each
    print(f"hashed {len(rows)} passwords")


def _pick(rng: random.Random, table: list[tuple[str, int]]) -> str:
    return rng.choices([k for k, _ in table], weights=[w for _, w in table])[0]


def top_up(c: psycopg.Connection) -> None:
    """Back every booked seat with a real booking: for each service, booked_count - confirmed legs travellers."""
    gaps = c.execute("""
        SELECT s.id, s.service_no, s.mode, s.base_fare, s.booked_count - COALESCE(l.n, 0) AS gap
        FROM services s LEFT JOIN (SELECT service_id, count(*) n FROM booking_legs WHERE status='confirmed'
                                    GROUP BY 1) l ON l.service_id = s.id
        WHERE s.booked_count > COALESCE(l.n, 0) AND s.created_by_incident_id IS NULL
        ORDER BY s.id""").fetchall()
    if not gaps:
        print("top-up: nothing to do (every booked seat already has a booking)")
        return
    rng = random.Random(20261127)
    seq = c.execute("SELECT count(*) FROM travellers WHERE email LIKE %s", (f"%@{GENERATED_DOMAIN}",)).fetchone()[0]
    trav, book, legs = [], [], []
    for sid, service_no, mode, fare, gap in gaps:
        for _ in range(gap):
            seq += 1
            first, last = rng.choice(FIRST), rng.choice(LAST)
            tier = _pick(rng, TIER)
            needs = rng.choice(["wheelchair assistance", "medical - insulin cool storage", "visual impairment assistance"]) \
                if tier == "special_assistance" else None
            email = f"{first.lower()}.{last.lower()}.g{seq:04d}@{GENERATED_DOMAIN}"
            trav.append((f"{first} {last}", email, f"+44 7700 {rng.randint(100000, 999999)}", _pick(rng, LANG),
                         _pick(rng, CHANNEL), tier, needs))
            book.append((f"G{seq:05d}", email, "standard" if mode == "rail" else rng.choice(["economy", "economy", "flex"]),
                         round(float(fare or 80) * rng.uniform(0.8, 1.3), 2)))
            legs.append((f"G{seq:05d}", sid))
    # Few round trips (the database may be far away): three set-based inserts in one transaction.
    with c.transaction():
        c.execute("UPDATE services s SET booked_count = s.booked_count - g.gap FROM unnest(%s::bigint[], %s::int[]) "
                  "AS g(id, gap) WHERE s.id = g.id", ([g[0] for g in gaps], [g[4] for g in gaps]))
        c.execute("INSERT INTO travellers(full_name,email,phone,preferred_language,preferred_channel,priority_tier,special_needs) "
                  "SELECT * FROM unnest(%s::text[],%s::text[],%s::text[],%s::text[],%s::text[],%s::text[],%s::text[])",
                  [list(col) for col in zip(*trav)])
        c.execute("INSERT INTO bookings(reference,traveller_id,status,fare_class,price_paid) "
                  "SELECT b.ref, t.id, 'confirmed', b.fare, b.price FROM unnest(%s::text[],%s::text[],%s::text[],%s::numeric[]) "
                  "AS b(ref, email, fare, price) JOIN travellers t ON t.email = b.email",
                  [list(col) for col in zip(*book)])
        c.execute("INSERT INTO booking_legs(booking_id,service_id,leg_seq,status) "
                  "SELECT bk.id, l.sid, 1, 'confirmed' FROM unnest(%s::text[],%s::bigint[]) AS l(ref, sid) "
                  "JOIN bookings bk ON bk.reference = l.ref", [list(col) for col in zip(*legs)])
    print(f"top-up: {len(legs)} generated travellers/bookings on {len(gaps)} services (booked_count unchanged)")


def clear_demo_passwords(c: psycopg.Connection) -> None:
    missing = c.execute("SELECT count(*) FROM users WHERE demo_password IS NOT NULL AND "
                        "(password_hash IS NULL OR password_hash NOT LIKE 'scrypt$%')").fetchone()[0]
    if missing:
        sys.exit(f"{missing} users have no hashed password yet: run hash-passwords first")
    with c.transaction():
        n = c.execute("UPDATE users SET demo_password = NULL WHERE demo_password IS NOT NULL").rowcount
    print(f"cleared {n} plain-text demo passwords")


def status(c: psycopg.Connection) -> None:
    q = lambda s, *a: c.execute(s, a).fetchone()[0]  # noqa: E731
    print("app_meta table:", "present" if q("SELECT to_regclass('public.app_meta')") else "missing (run migrate)")
    print("hashed passwords:", q("SELECT count(*) FROM users WHERE password_hash LIKE 'scrypt$%%'"), "of", q("SELECT count(*) FROM users"))
    print("plain demo_password values:", q("SELECT count(*) FROM users WHERE demo_password IS NOT NULL"))
    print("generated travellers:", q("SELECT count(*) FROM travellers WHERE email LIKE %s", f"%@{GENERATED_DOMAIN}"))
    print("seats without a booking:", q("""SELECT COALESCE(sum(s.booked_count - COALESCE(l.n,0)),0) FROM services s
        LEFT JOIN (SELECT service_id, count(*) n FROM booking_legs WHERE status='confirmed' GROUP BY 1) l ON l.service_id=s.id"""))


COMMANDS = {"migrate": migrate, "hash-passwords": hash_passwords, "top-up": top_up,
            "clear-demo-passwords": clear_demo_passwords, "status": status}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in COMMANDS:
        sys.exit(__doc__)
    with connect() as conn:
        COMMANDS[sys.argv[1]](conn)
