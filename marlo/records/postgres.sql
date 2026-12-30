-- What PostgreSQL gets besides the tables of schema.sql: who may do what, and to which rows (block 12).
-- marlo/records/postgres.py runs this once, after making the tables.

-- SQLite has this built in. Marlo only asks for simple paths such as '$.order.customer_id'.
CREATE FUNCTION json_extract(document text, path text) RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE
    AS $$ SELECT document::jsonb #>> string_to_array(substr(path, 3), '.') $$;

CREATE FUNCTION no_change() RETURNS trigger LANGUAGE plpgsql
    AS $$ BEGIN RAISE EXCEPTION 'history cannot be changed or deleted'; END $$;

CREATE TABLE about (version BIGINT NOT NULL);

REVOKE ALL ON SCHEMA marlo FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA marlo FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA marlo FROM PUBLIC;
GRANT USAGE ON SCHEMA marlo TO marlo_shop, marlo_door, marlo_loader;
GRANT SELECT ON about TO marlo_shop, marlo_door, marlo_loader;
GRANT EXECUTE ON FUNCTION json_extract TO marlo_shop;

-- The heart of it: every table with a shop_id shows and takes only the rows of the shop that the statement is for.
-- With no shop set there are no rows at all. FORCE: not even the owner of the tables is let off.
DO $$
DECLARE t text;
BEGIN
    FOR t IN SELECT table_name FROM information_schema.columns
             WHERE table_schema = 'marlo' AND column_name = 'shop_id' AND table_name <> 'logins'
    LOOP
        EXECUTE format('ALTER TABLE marlo.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE marlo.%I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY own_shop ON marlo.%I USING (shop_id = current_setting(''marlo.shop'', true)) '
                       'WITH CHECK (shop_id = current_setting(''marlo.shop'', true))', t);
        EXECUTE format('GRANT SELECT ON marlo.%I TO marlo_shop', t);
    END LOOP;
END $$;

-- The desk, for one shop: it adds, and changes only how far something is. It cannot touch prices, stock counts,
-- credit limits or staff, and it can never change or delete history.
GRANT INSERT ON orders, order_items, requests, events, invoices, deliveries, trust_events, practice_reports, inbox,
    payment_events TO marlo_shop;
GRANT UPDATE (status) ON orders, invoices TO marlo_shop;
GRANT UPDATE (status, form, checked, check_number, heard, duplicate_of) ON requests TO marlo_shop;
GRANT UPDATE (done) ON inbox TO marlo_shop;
GRANT DELETE ON deliveries TO marlo_shop;  -- undoing a delivery

-- Payments: only those recorded on the desk, which have numbers of their own.
GRANT INSERT, DELETE ON payments TO marlo_shop;
CREATE POLICY desk_adds ON payments AS RESTRICTIVE FOR INSERT TO marlo_shop WITH CHECK (payment_id LIKE 'DESK-%');
CREATE POLICY desk_takes_back ON payments AS RESTRICTIVE FOR DELETE TO marlo_shop USING (payment_id LIKE 'DESK-%');

-- The door: signing in, before a shop is known. It sees no shop's data, and the desk's role sees no passwords.
ALTER TABLE logins ENABLE ROW LEVEL SECURITY;
ALTER TABLE sessions ENABLE ROW LEVEL SECURITY;
CREATE POLICY door ON logins TO marlo_door USING (true);
CREATE POLICY door ON sessions TO marlo_door USING (true);
GRANT SELECT, INSERT, UPDATE ON logins TO marlo_door;
GRANT SELECT, INSERT, DELETE ON sessions TO marlo_door;

-- Loading a shop's CSV files. Only the administrator may become this role, and it too is held to one shop.
GRANT SELECT, INSERT, UPDATE, DELETE ON shops, staff, products, product_units, product_nicknames, unit_names,
    substitutes, customers, customer_nicknames, orders, order_items, payments TO marlo_loader;
GRANT SELECT ON requests TO marlo_loader;
GRANT SELECT, DELETE ON deliveries TO marlo_loader;
