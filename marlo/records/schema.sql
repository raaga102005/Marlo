-- One shop's facts. Every table starts with shop_id, so several shops can share
-- one database later without changing any table.
-- Money is stored in paise and quantities in thousandths, both as whole numbers,
-- so sums are exact.

CREATE TABLE shops (
    shop_id TEXT PRIMARY KEY,
    name    TEXT NOT NULL,
    city    TEXT NOT NULL
) STRICT;

-- Who may decide on orders. Someone who is not on this list cannot sign in either (block 12).
CREATE TABLE staff (
    shop_id TEXT NOT NULL REFERENCES shops,
    name    TEXT NOT NULL,
    role    TEXT NOT NULL,
    PRIMARY KEY (shop_id, name)
) STRICT;

CREATE TABLE products (
    shop_id     TEXT NOT NULL REFERENCES shops,
    product_id  TEXT NOT NULL,
    name        TEXT NOT NULL,
    name_hi     TEXT NOT NULL,
    category    TEXT NOT NULL,
    base_unit   TEXT NOT NULL,                       -- stock is counted in this unit
    stock_milli INTEGER NOT NULL CHECK (stock_milli >= 0),  -- as last counted; see deliveries
    PRIMARY KEY (shop_id, product_id)
) STRICT;

-- What a product is sold in. A bori of sugar is 50 kg; a bori of salt is 50 packets.
CREATE TABLE product_units (
    shop_id     TEXT NOT NULL,
    product_id  TEXT NOT NULL,
    unit        TEXT NOT NULL,
    size_milli  INTEGER NOT NULL CHECK (size_milli > 0),  -- how many base units it holds
    price_paise INTEGER NOT NULL CHECK (price_paise > 0), -- price of one of this unit
    PRIMARY KEY (shop_id, product_id, unit),
    FOREIGN KEY (shop_id, product_id) REFERENCES products
) STRICT;

CREATE TABLE product_nicknames (
    shop_id    TEXT NOT NULL,
    product_id TEXT NOT NULL,
    nickname   TEXT NOT NULL,
    PRIMARY KEY (shop_id, product_id, nickname),
    FOREIGN KEY (shop_id, product_id) REFERENCES products
) STRICT;

CREATE TABLE unit_names (
    shop_id TEXT NOT NULL REFERENCES shops,
    unit    TEXT NOT NULL,
    name    TEXT NOT NULL,
    PRIMARY KEY (shop_id, name)
) STRICT;

CREATE TABLE substitutes (
    shop_id       TEXT NOT NULL,
    product_id    TEXT NOT NULL,
    substitute_id TEXT NOT NULL CHECK (substitute_id <> product_id),
    rank          INTEGER NOT NULL,                  -- 1 is the shop's first choice
    PRIMARY KEY (shop_id, product_id, substitute_id),
    FOREIGN KEY (shop_id, product_id) REFERENCES products,
    FOREIGN KEY (shop_id, substitute_id) REFERENCES products (shop_id, product_id)
) STRICT;

CREATE TABLE customers (
    shop_id            TEXT NOT NULL REFERENCES shops,
    customer_id        TEXT NOT NULL,
    name               TEXT NOT NULL,
    contact            TEXT NOT NULL,
    phone              TEXT NOT NULL,
    area               TEXT NOT NULL,
    credit_limit_paise INTEGER NOT NULL CHECK (credit_limit_paise >= 0),
    credit_days        INTEGER NOT NULL CHECK (credit_days >= 0),
    PRIMARY KEY (shop_id, customer_id)
) STRICT;

CREATE TABLE customer_nicknames (
    shop_id     TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    nickname    TEXT NOT NULL,
    PRIMARY KEY (shop_id, customer_id, nickname),
    FOREIGN KEY (shop_id, customer_id) REFERENCES customers
) STRICT;

-- 'approved' = promised but not delivered yet: it holds stock and credit.
-- 'delivered' = the stock has left and the customer owes for it.
-- 'cancelled' = approved once, then called off: it holds nothing and nobody owes for it.
CREATE TABLE orders (
    shop_id     TEXT NOT NULL,
    order_id    TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    order_date  TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('approved', 'delivered', 'cancelled')),
    PRIMARY KEY (shop_id, order_id),
    FOREIGN KEY (shop_id, customer_id) REFERENCES customers
) STRICT;

CREATE TABLE order_items (
    shop_id          TEXT NOT NULL,
    order_id         TEXT NOT NULL,
    line             INTEGER NOT NULL,
    product_id       TEXT NOT NULL,
    unit             TEXT NOT NULL,
    quantity_milli   INTEGER NOT NULL CHECK (quantity_milli > 0),
    unit_price_paise INTEGER NOT NULL CHECK (unit_price_paise > 0), -- price on that day
    PRIMARY KEY (shop_id, order_id, line),
    FOREIGN KEY (shop_id, order_id) REFERENCES orders,
    FOREIGN KEY (shop_id, product_id, unit) REFERENCES product_units
) STRICT;

CREATE TABLE payments (
    shop_id      TEXT NOT NULL,
    payment_id   TEXT NOT NULL,
    paid_on      TEXT NOT NULL,
    customer_id  TEXT NOT NULL,
    order_id     TEXT,                               -- empty when paid "on account"
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
    method       TEXT NOT NULL,
    PRIMARY KEY (shop_id, payment_id),
    FOREIGN KEY (shop_id, customer_id) REFERENCES customers,
    FOREIGN KEY (shop_id, order_id) REFERENCES orders
) STRICT;

-- Everything below belongs to the Order book (block 5). It is never in the CSV files, and
-- rebuilding the shop keeps it.

-- Every message that came in, with its order number. A row here holds no stock or credit:
-- only approving it adds a row to `orders`, under the same number. `status` is the decision;
-- what became of an approved order is in `orders`.
CREATE TABLE requests (
    shop_id      TEXT NOT NULL REFERENCES shops,
    order_id     TEXT NOT NULL,
    received_at  TEXT NOT NULL,
    sender       TEXT,                               -- empty when a clerk typed the message
    message      TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('waiting', 'approved', 'rejected')),
    duplicate_of TEXT,                               -- an earlier request with the same words
    form         TEXT,                               -- what the AI read, as JSON
    checked      TEXT,                               -- the latest check, as JSON
    check_number INTEGER NOT NULL DEFAULT 0,         -- goes up with every check
    media        TEXT,                               -- a voice note or photo, as JSON: kind, file, mime
    heard        TEXT,                               -- what the AI wrote down from it
    source       TEXT,                               -- where it came from, such as whatsapp:wamid.1
    PRIMARY KEY (shop_id, order_id)
) STRICT;

-- The same WhatsApp message can be delivered to Marlo more than once.
CREATE UNIQUE INDEX requests_source ON requests (shop_id, source);

-- Every step, in order. Rows are only ever added.
CREATE TABLE events (
    event_id INTEGER PRIMARY KEY,
    shop_id  TEXT NOT NULL,
    order_id TEXT NOT NULL,
    at       TEXT NOT NULL,
    action   TEXT NOT NULL,
    by       TEXT NOT NULL,                          -- a person's name, or 'Marlo'
    reason   TEXT,
    model    TEXT,                                   -- the AI model, for steps that used one
    cost_usd TEXT,
    detail   TEXT,                                   -- what was read, checked or decided, as JSON
    FOREIGN KEY (shop_id, order_id) REFERENCES requests
) STRICT;

CREATE TRIGGER events_never_change BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'history cannot be changed'); END;
CREATE TRIGGER events_never_go BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'history cannot be deleted'); END;

-- One draft per order. Its lines are the order's own lines, at the prices approved.
CREATE TABLE invoices (
    shop_id     TEXT NOT NULL,
    order_id    TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    due_date    TEXT NOT NULL,
    total_paise INTEGER NOT NULL CHECK (total_paise >= 0),
    status      TEXT NOT NULL CHECK (status IN ('draft', 'cancelled')),
    PRIMARY KEY (shop_id, order_id),
    FOREIGN KEY (shop_id, order_id) REFERENCES orders
) STRICT;

-- What left the shop since the stock was last counted: one row per product of a delivered order.
-- When a rebuild brings a new count for a product, its rows go, because the count includes them.
CREATE TABLE deliveries (
    shop_id        TEXT NOT NULL,
    order_id       TEXT NOT NULL,
    product_id     TEXT NOT NULL,
    quantity_milli INTEGER NOT NULL CHECK (quantity_milli >= 0),  -- in base units
    PRIMARY KEY (shop_id, order_id, product_id),
    FOREIGN KEY (shop_id, order_id) REFERENCES orders,
    FOREIGN KEY (shop_id, product_id) REFERENCES products
) STRICT;

-- How far Marlo is trusted (block 9). Levels, the owner's settings and the off switch are worked out
-- from these rows, which are only ever added. The track record itself is counted from `events`.
CREATE TABLE trust_events (
    trust_event_id INTEGER PRIMARY KEY,
    shop_id     TEXT NOT NULL REFERENCES shops,
    at          TEXT NOT NULL,
    action      TEXT NOT NULL,
    by          TEXT NOT NULL,                       -- a person's name, or 'Marlo'
    customer_id TEXT,                                -- empty when it is about the whole shop
    reason      TEXT,
    detail      TEXT
) STRICT;

CREATE TRIGGER trust_events_never_change BEFORE UPDATE ON trust_events
BEGIN SELECT RAISE(ABORT, 'history cannot be changed'); END;
CREATE TRIGGER trust_events_never_go BEFORE DELETE ON trust_events
BEGIN SELECT RAISE(ABORT, 'history cannot be deleted'); END;

-- Marlo's answers to a shop's past messages, compared with the orders the shop recorded.
CREATE TABLE practice_reports (
    shop_id   TEXT NOT NULL REFERENCES shops,
    report_id INTEGER NOT NULL,
    at        TEXT NOT NULL,
    read_by   TEXT NOT NULL,                         -- the AI model, or that the answers were prepared
    results   TEXT NOT NULL,                         -- one entry for each message, as JSON
    PRIMARY KEY (shop_id, report_id)
) STRICT;

-- What WhatsApp sent, kept the moment it arrives and before anything is done with it (block 10).
CREATE TABLE inbox (
    shop_id     TEXT NOT NULL REFERENCES shops,
    source      TEXT NOT NULL,
    received_at TEXT NOT NULL,
    sender      TEXT,                                -- empty for news about a message Marlo sent
    sent_at     TEXT,                                -- when the customer sent it
    body        TEXT NOT NULL,                       -- as it came, as JSON
    done        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (shop_id, source)
) STRICT;

-- What customers said about paying, and every reminder: written, approved by whom, sent (block 11).
CREATE TABLE payment_events (
    payment_event_id INTEGER PRIMARY KEY,
    shop_id     TEXT NOT NULL REFERENCES shops,
    at          TEXT NOT NULL,
    action      TEXT NOT NULL,
    by          TEXT NOT NULL,                       -- a person's name, or 'Marlo'
    customer_id TEXT NOT NULL,
    reason      TEXT,                                -- the customer's words, or what went wrong
    detail      TEXT NOT NULL
) STRICT;

CREATE TRIGGER payment_events_never_change BEFORE UPDATE ON payment_events
BEGIN SELECT RAISE(ABORT, 'history cannot be changed'); END;
CREATE TRIGGER payment_events_never_go BEFORE DELETE ON payment_events
BEGIN SELECT RAISE(ABORT, 'history cannot be deleted'); END;

-- Who may sign in, and to which shop (block 12). One username belongs to one shop. Rows are never deleted.
-- These two tables are asked before the shop is known, so only marlo/logins.py may use them.
CREATE TABLE logins (
    username      TEXT PRIMARY KEY,                  -- in small letters
    shop_id       TEXT NOT NULL,
    name          TEXT NOT NULL,                     -- the name in `staff`; the role comes from there
    password_hash TEXT NOT NULL,
    active        INTEGER NOT NULL DEFAULT 1,
    tries         INTEGER NOT NULL DEFAULT 0,        -- wrong passwords in a row
    wait_until    TEXT                               -- after too many of them
) STRICT;

CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,                     -- the browser has the token itself
    username   TEXT NOT NULL REFERENCES logins,
    until      TEXT NOT NULL
) STRICT;

-- 0 is from before the Order book, 1 before the Approval desk, 2 before Trust, 3 before Connections, 4 before
-- Payments, 5 before Logins
PRAGMA user_version = 6;
