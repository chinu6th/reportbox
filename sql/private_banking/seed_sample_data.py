"""Add deterministic sample data to the Private Banking star schema.

The owner's original rows (ids 1-3, portfolio ids 4-6) are never touched.
All added rows use ids >= 1001 (portfolio ids >= 100001), so they can be
removed cleanly with ``--remove``.

Data shape
- 60 customers, 12 relationship managers, 12 products, ~85 accounts
- 24 month-end snapshot dates (2023-01-31 ... 2024-12-31)
- one fact row per position (account x product) per month while it is open
  -> AUM is a point-in-time balance per snapshot; NNA and revenue are monthly flows

Usage (from the project root):
    python sql/private_banking/seed_sample_data.py --dry-run
    python sql/private_banking/seed_sample_data.py
    python sql/private_banking/seed_sample_data.py --remove
Connection settings come from the pb_postgres_admin profile
(config/databases.yaml); the password from the variable named in password_env.
"""
from __future__ import annotations

import argparse
import calendar
import random
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402

from src.config import get_config  # noqa: E402

SEED = 20261129
ID_START = 1001
PORTFOLIO_ID_START = 100001
PROFILE = "pb_postgres_admin"  # sample data needs a write-capable login; never the app profile
MONTHS = [(2023 + (i // 12), (i % 12) + 1) for i in range(24)]

FIRST = ["Aarav", "Wei", "Sofia", "James", "Priya", "Lukas", "Mei", "Omar", "Elena", "Daniel",
         "Hana", "Rahul", "Chloe", "Mateo", "Aisha", "Henry", "Yuki", "Isabel", "Arjun", "Nora"]
LAST = ["Lim", "Patel", "Garcia", "Muller", "Wong", "Khan", "Rossi", "Tan", "Schmidt", "Lee",
        "Fernandez", "Sato", "Brown", "Kumar", "Martin", "Chua", "Novak", "Haddad", "Silva", "Ng"]
DOMICILES = {  # domicile -> (region, typical currency)
    "Singapore": ("APAC", "SGD"), "India": ("APAC", "USD"), "Hong Kong": ("APAC", "HKD"),
    "United Kingdom": ("EMEA", "GBP"), "Spain": ("EMEA", "EUR"), "Switzerland": ("EMEA", "CHF"),
    "UAE": ("EMEA", "USD"), "USA": ("Americas", "USD"), "Canada": ("Americas", "USD"),
    "Brazil": ("Americas", "USD"),
}
RM_NAMES = ["Grace Ho", "Vikram Rao", "Ken Watanabe", "Linda Koh", "Oliver Smith", "Anna Weber",
            "Marco Bianchi", "Fatima Al Sayed", "Robert Clark", "Julia Santos", "Michael Reed", "Laura Diaz"]
RM_REGIONS = ["APAC"] * 4 + ["EMEA"] * 4 + ["Americas"] * 4
DEPARTMENTS = ["Private Banking", "Wealth Management", "Investment Advisory"]
PRODUCTS = [  # name, type, risk, issuer
    ("Asia Dividend Equity Fund", "Equity", "High", "BlackRock"),
    ("US Technology Equity", "Equity", "High", "Vanguard"),
    ("Global Infrastructure Equity", "Equity", "Medium", "UBS"),
    ("European Value Equity", "Equity", "Medium", "Amundi"),
    ("Multi-Asset Income Fund", "Fund", "Medium", "JPMorgan"),
    ("Sustainable Balanced Fund", "Fund", "Medium", "Schroders"),
    ("Global Macro Fund", "Fund", "High", "Bridgewater"),
    ("Capital Preservation Fund", "Fund", "Low", "Fidelity"),
    ("US Treasury 5Y", "Bond", "Low", "US Treasury"),
    ("Singapore Government Bond 10Y", "Bond", "Low", "MAS"),
    ("Investment Grade Corporate Bond", "Bond", "Medium", "PIMCO"),
    ("Emerging Market Debt", "Bond", "High", "Templeton"),
]
RISK_PREFERENCE = {
    "Conservative": {"Low": 6, "Medium": 3, "High": 1},
    "Balanced": {"Low": 3, "Medium": 5, "High": 2},
    "Aggressive": {"Low": 1, "Medium": 3, "High": 6},
}
MONTHLY_RETURN = {"Low": (0.003, 0.006), "Medium": (0.005, 0.018), "High": (0.008, 0.035)}
ANNUAL_FEE = {"Equity": 0.012, "Fund": 0.009, "Bond": 0.005}
START_AUM = {"Retail": (50_000, 400_000), "HNW": (800_000, 6_000_000), "UHNW": (8_000_000, 35_000_000)}


def month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def build(rng: random.Random) -> dict[str, list[tuple]]:
    customers, accounts, products, dates, rms, facts = [], [], [], [], [], []

    for i, (name, ptype, risk, issuer) in enumerate(PRODUCTS):
        products.append((ID_START + i, name, ptype, risk, issuer))
    for i, name in enumerate(RM_NAMES):
        hire = date(rng.randint(2008, 2022), rng.randint(1, 12), rng.randint(1, 28))
        rms.append((ID_START + i, name, RM_REGIONS[i], rng.choice(DEPARTMENTS), hire))
    for i, (year, month) in enumerate(MONTHS):
        d = month_end(year, month)
        dates.append((ID_START + i, d, year, (month - 1) // 3 + 1, month, d.day))

    names = rng.sample([f"{f} {l}" for f in FIRST for l in LAST], 60)
    account_id = ID_START
    portfolio_id = PORTFOLIO_ID_START
    for i, name in enumerate(names):
        customer_id = ID_START + i
        segment = rng.choices(["Retail", "HNW", "UHNW"], weights=[50, 35, 15])[0]
        domicile = rng.choice(list(DOMICILES))
        region, currency = DOMICILES[domicile]
        risk_profile = rng.choice(list(RISK_PREFERENCE))
        customers.append((customer_id, name, segment, domicile, risk_profile))
        rm_id = rng.choice([rm[0] for rm in rms if rm[2] == region])

        for _ in range(1 if segment == "Retail" else rng.randint(1, 2)):
            closed = rng.random() < 0.12
            accounts.append((
                account_id,
                rng.choice(["Savings", "Investment", "Brokerage"]),
                currency if rng.random() < 0.8 else "USD",
                date(rng.randint(2015, 2022), rng.randint(1, 12), rng.randint(1, 28)),
                "Closed" if closed else "Active",
            ))
            last_month = rng.randint(6, 20) if closed else len(MONTHS) - 1
            weights = RISK_PREFERENCE[risk_profile]
            chosen = set()
            for _ in range(rng.randint(1, 2)):
                product = rng.choices(products, weights=[weights[p[3]] for p in products])[0]
                if product[0] in chosen:
                    continue
                chosen.add(product[0])
                low, high = START_AUM[segment]
                aum = rng.uniform(low, high)
                first_month = 0 if rng.random() < 0.75 else rng.randint(1, 12)
                mean, stdev = MONTHLY_RETURN[product[3]]
                for m in range(first_month, last_month + 1):
                    nna = 0.0
                    if rng.random() < 0.3:
                        nna = rng.gauss(0.01, 0.04) * aum
                    aum = max(0.0, aum * (1 + rng.gauss(mean, stdev)) + nna)
                    revenue = aum * ANNUAL_FEE[product[2]] / 12
                    facts.append((
                        portfolio_id, customer_id, account_id, product[0], ID_START + m, rm_id,
                        round(aum, 2), round(revenue, 2), round(nna, 2),
                    ))
                    portfolio_id += 1
            account_id += 1

    return {
        "dim_customer": customers, "dim_account": accounts, "dim_product": products,
        "dim_date": dates, "dim_relationship_manager": rms, "fact_portfolio": facts,
    }


INSERTS = {
    "dim_customer": "INSERT INTO public.dim_customer (customer_id, name, segment, domicile, risk_profile) VALUES (%s,%s,%s,%s,%s)",
    "dim_account": "INSERT INTO public.dim_account (account_id, account_type, currency, opened_date, status) VALUES (%s,%s,%s,%s,%s)",
    "dim_product": "INSERT INTO public.dim_product (product_id, product_name, product_type, risk_level, issuer) VALUES (%s,%s,%s,%s,%s)",
    "dim_date": "INSERT INTO public.dim_date (date_id, full_date, year, quarter, month, day) VALUES (%s,%s,%s,%s,%s,%s)",
    "dim_relationship_manager": "INSERT INTO public.dim_relationship_manager (rm_id, name, region, department, hire_date) VALUES (%s,%s,%s,%s,%s)",
    "fact_portfolio": "INSERT INTO public.fact_portfolio (portfolio_id, customer_id, account_id, product_id, date_id, rm_id, aum_value, revenue, nna_value) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
}
KEYS = {
    "dim_customer": "customer_id", "dim_account": "account_id", "dim_product": "product_id",
    "dim_date": "date_id", "dim_relationship_manager": "rm_id", "fact_portfolio": "portfolio_id",
}
DIM_ORDER = ["dim_customer", "dim_account", "dim_product", "dim_date", "dim_relationship_manager"]


def connect() -> psycopg.Connection:
    profile = get_config().databases[PROFILE]
    if profile.adapter != "postgresql":
        raise SystemExit(f"This script supports PostgreSQL only (profile adapter: {profile.adapter})")
    return psycopg.connect(
        host=profile.host, port=profile.port, dbname=profile.database,
        user=profile.user, password=profile.password(), connect_timeout=10,
    )


def reset_sequences(cur: psycopg.Cursor) -> None:
    for table, key in KEYS.items():
        cur.execute(
            f"SELECT setval(pg_get_serial_sequence('public.{table}', '{key}'), "
            f"COALESCE((SELECT max({key}) FROM public.{table}), 1))"
        )


def counts(cur: psycopg.Cursor) -> dict[str, int]:
    result = {}
    for table in KEYS:
        cur.execute(f"SELECT count(*) FROM public.{table}")
        result[table] = cur.fetchone()[0]
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="show what would be inserted, change nothing")
    parser.add_argument("--remove", action="store_true", help="delete the added sample rows (ids >= 1001)")
    args = parser.parse_args()

    data = build(random.Random(SEED))
    if args.dry_run:
        for table, rows in data.items():
            print(f"{table:<26} +{len(rows)} rows")
        return

    with connect() as conn, conn.cursor() as cur:
        if args.remove:
            cur.execute("DELETE FROM public.fact_portfolio WHERE portfolio_id >= %s", (PORTFOLIO_ID_START,))
            for table in DIM_ORDER:
                cur.execute(f"DELETE FROM public.{table} WHERE {KEYS[table]} >= %s", (ID_START,))
            reset_sequences(cur)
            print("Removed sample rows. Remaining:", counts(cur))
            return

        cur.execute("SELECT count(*) FROM public.dim_customer WHERE customer_id >= %s", (ID_START,))
        if cur.fetchone()[0]:
            raise SystemExit("Sample data is already present. Run with --remove first to reload it.")

        for table in DIM_ORDER + ["fact_portfolio"]:
            cur.executemany(INSERTS[table], data[table])
        reset_sequences(cur)
        print("Inserted sample rows. Table counts now:", counts(cur))


if __name__ == "__main__":
    main()
