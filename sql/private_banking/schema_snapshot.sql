-- Private Banking star schema: snapshot of the EXISTING database (documentation only).
-- Captured 2026-11-29 from PostgreSQL 18.6, database `postgres`, schema `public`
-- (information_schema + pg_catalog). ReportBox never runs this file; the data already exists.
-- Live catalog at runtime: MCP tool list_schema_objects.

CREATE TABLE public.dim_customer (
    customer_id   SERIAL PRIMARY KEY,
    name          VARCHAR(100),          -- PII (knowledge/private_banking/policy.yaml)
    segment       VARCHAR(50),           -- Retail | HNW | UHNW
    domicile      VARCHAR(50),
    risk_profile  VARCHAR(50)            -- Conservative | Balanced | Aggressive
);

CREATE TABLE public.dim_account (
    account_id    SERIAL PRIMARY KEY,
    account_type  VARCHAR(50),           -- Savings | Investment | Brokerage
    currency      VARCHAR(10),
    opened_date   DATE,
    status        VARCHAR(20)            -- Active | Closed
);

CREATE TABLE public.dim_product (
    product_id    SERIAL PRIMARY KEY,
    product_name  VARCHAR(100),
    product_type  VARCHAR(50),           -- Equity | Fund | Bond
    risk_level    VARCHAR(20),           -- Low | Medium | High
    issuer        VARCHAR(100)
);

CREATE TABLE public.dim_date (
    date_id       SERIAL PRIMARY KEY,    -- surrogate key, NOT yyyymmdd
    full_date     DATE,
    year          INT,
    quarter       INT,
    month         INT,
    day           INT
);

CREATE TABLE public.dim_relationship_manager (
    rm_id         SERIAL PRIMARY KEY,
    name          VARCHAR(100),          -- PII (employee)
    region        VARCHAR(50),           -- APAC | EMEA | Americas
    department    VARCHAR(50),
    hire_date     DATE
);

CREATE TABLE public.fact_portfolio (
    portfolio_id  SERIAL PRIMARY KEY,
    customer_id   INT REFERENCES public.dim_customer (customer_id),
    account_id    INT REFERENCES public.dim_account (account_id),
    product_id    INT REFERENCES public.dim_product (product_id),
    date_id       INT REFERENCES public.dim_date (date_id),
    rm_id         INT REFERENCES public.dim_relationship_manager (rm_id),
    aum_value     NUMERIC(18,2),         -- point-in-time balance at the snapshot date (never sum across dates)
    revenue       NUMERIC(18,2),         -- flow for the period
    nna_value     NUMERIC(18,2)          -- flow for the period; negative = net outflow
);
