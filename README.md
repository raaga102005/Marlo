# Marlo

Marlo turns messy Hindi and English order messages into approved orders for small
Indian wholesalers. It is built in 12 blocks: see [the block plan](docs/build-blocks.md).

| Block | Status |
| --- | --- |
| 1. Shop records | Built |
| 2. Test bench | Built |
| 3 to 12 | Not started |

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

## Block 2: Test bench

100 made-up order messages with their correct orders, and the code that scores any version of
Marlo against them. 70 messages are open, in `data/bench/open.csv`. The other 30 stay hidden
while the Reader is tuned.

### Run it

```
python -m marlo.records.build
python -m marlo.bench bad
```

`bad` is a reader with 17 mistakes planted on purpose (`marlo/bench/bad_reader.py`). The bench
should report 53 correct, 6 caught and 11 missed. To score a real reader, name any function
that takes a `Message` and returns a `Reply` (both in `marlo/forms.py`):

```
python -m marlo.bench marlo.reader:read
```

It prints the totals and writes every answer to `bench-results.csv`.

### What the scores mean

| Verdict | Meaning |
| --- | --- |
| Correct | Everything is right, including what was left blank for a person to ask about |
| Caught | Something is wrong, but each wrong part is blank or matches nothing in the shop, so a person would be asked |
| Missed | Something is wrong and nothing would have warned anyone. A left-out item is always missed |

It also reports cost and seconds per message. A reader that fails counts as caught, because the
message goes to a person to type in, and failures are shown separately.

The bench scores two kinds of answer. A `Form` is in the customer's words and comes from the
Reader (block 3). Any of the shop's names for the same product counts as right, but "toor dal"
for "dal" does not, because that is a guess. A `Draft` is in the shop's terms and comes from the
Checker (block 4).

### How the correct answers were decided

- No quantity, or "do teen kilo" (two or three): ask.
- No unit: ask, unless the shop sells that product only one way.
- A name that fits several products ("dal", "surf", "parle g"): ask.
- "The usual" or "same as last time": ask. The Investigator (block 8) will suggest an answer.
- A correction inside the message: only the final version counts.
- Greetings, payments, complaints and price questions: not an order.
- Who is ordering comes from the phone number, or from the message if a clerk typed it in.

Stock, price and credit are not scored here. They have one right answer for each order, so the
Checker's own tests cover them.

### The hidden messages

`data/bench/hidden.csv` is not in this repo, and Git ignores it. Its fingerprint is in
`hidden.sha256`, so when the file is published with the final score, anyone can check that it
never changed. With the file in place, add `--hidden` to get totals only.

### Changing a message

Edit `open.csv` (in Excel, save as "CSV UTF-8"), then run `python -m pytest`. The tests check every
answer against the shop records.
