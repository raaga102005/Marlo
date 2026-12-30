-- One shop's facts. Every table starts with shop_id, so several shops can share
-- one database later without changing any table.
-- Money is stored in paise and quantities in thousandths, both as whole numbers,
-- so sums are exact.

CREATE TABLE shops (
    shop_id TEXT PRIMARY KEY,
    name    TEXT NOT NULL,
    city    TEXT NOT NULL
) STRICT;

CREATE TABLE products (
    shop_id     TEXT NOT NULL REFERENCES shops,
    product_id  TEXT NOT NULL,
    name        TEXT NOT NULL,
    name_hi     TEXT NOT NULL,
    category    TEXT NOT NULL,
    base_unit   TEXT NOT NULL,                       -- stock is counted in this unit
    stock_milli INTEGER NOT NULL CHECK (stock_milli >= 0),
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
CREATE TABLE orders (
    shop_id     TEXT NOT NULL,
    order_id    TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    order_date  TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('approved', 'delivered')),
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
