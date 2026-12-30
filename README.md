# Marlo

Marlo turns messy Hindi and English order messages into approved orders for small
Indian wholesalers. It is built in 12 blocks: see [the block plan](docs/build-blocks.md).

| Block | Status |
| --- | --- |
| 1. Shop records | Built |
| 2 to 12 | Not started |

## Block 1: Shop records

One made-up grocery (kirana) wholesaler in SQLite, behind read-only Python functions.
Customers, prices, stock and phone numbers are all invented. Brand names are used only
because customers order by them.

### Run it

Needs Python 3.11 or newer and nothing else. Use `py` instead of `python` if that is how
Windows starts Python for you.

```
python -m marlo.records.build
python look_up.py cheeni
python look_up.py "sharma ji"
```

To run the tests: `pip install -r requirements-dev.txt`, then `python -m pytest`.

### What it answers

| Function | Answer |
| --- | --- |
| `find_product(text)` | Every product with that name or nickname, in Hindi or English |
| `find_unit(text)` | The shop's word for a unit: "sack" is a bori |
| `find_customer(text)` | Every customer with that name, nickname or phone number |
| `list_products()`, `get_product(id)` | A product, its units, their sizes and prices |
| `get_price(product, unit)` | Today's price for one of that unit |
| `check_stock(product)` | In the shop, promised to approved orders, and available |
| `get_substitutes(product)` | Replacements the shop allows, first choice first |
| `list_customers()`, `get_customer(id)` | A customer, their credit limit and credit days |
| `get_balance(customer)` | Owed, promised, and credit left (below zero is over the limit) |
| `recent_orders(customer, product, limit)` | Past orders, newest first, at the prices of that day |
| `payment_history(customer)` | Each bill with its due date and what was paid, and every payment |

### Rules it keeps

- An ambiguous name returns every candidate. Choosing or asking is a later block's job.
- An unknown id raises `NotFound`. Unreadable records raise `RecordsUnavailable`, so
  nothing downstream can mistake a failure for "in stock".
- The database is opened read-only. Only the Order book (block 5) will write orders.
- Every table has a `shop_id`, and every lookup stays inside one shop.
- Approved orders that are not delivered yet hold both stock and credit.

### Changing the shop

Edit the CSV files in `data/kirana` (Excel works: save as "CSV UTF-8"), then run the build
command again. If a row is wrong, the build names the file and row and keeps the old database.

### Left out on purpose

Spelling mistakes ("chinni") belong to the Checker, block 4. Special prices for one
customer and GST are not in the spec, so every customer sees one price and no tax is shown.
