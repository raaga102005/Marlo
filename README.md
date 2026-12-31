# Marlo

Marlo turns messy Hindi and English order messages into approved orders for small
Indian wholesalers. It is built in 12 blocks: see [the block plan](docs/build-blocks.md).

| Block | Status |
| --- | --- |
| 1. Shop records | Built |
| 2. Test bench | Built |
| 3. Reader | Built: 69 of the 70 open messages fully correct |
| 4. Checker | Built: all 70 open messages matched correctly |
| 5. Order book | Built: approving twice creates one order and one invoice |
| 6. Approval desk | Built: runs on your own computer, not online yet |
| 7. Order flow | Built: an order survives a restart while it waits, or halfway through a step |
| 8. Investigator | Built: suggests what an unclear order means, with the past orders behind it. 19 of 20 right, none wrong |
| 9. Trust | Built: small orders can pass for customers the owner picks, and one mistake ends that. Practice report and model comparison run with live AI |
| 10. Connections | Built: a voice note becomes a draft invoice in Tally. The AI part was tried live on seven made-up samples; not yet with real WhatsApp or Tally |
| 11. Payment follow-up | Built: drafts reminders for late payments, and none leaves without a person. With the AI, 7 of 8 made-up cases right |
| 12. Shops and logins | Built: a login opens one shop only, and tests show it cannot read or change another's data. Not yet online |

## Block 1: Shop records

One made-up grocery (kirana) wholesaler in SQLite, behind read-only Python functions.
Customers, prices, stock and phone numbers are all invented. Brand names are used only
because customers order by them.

### Run it

Needs Python 3.11 or newer. Only the Reader (block 3) needs anything installed. Use `py` instead of `python` if that is how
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
| `product_names()`, `customer_names()` | Every name and nickname, for the Checker's spelling match |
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
- The lookups open the database read-only. Only the Order book (block 5) writes orders.
- Every table has a `shop_id`, and every lookup stays inside one shop (see block 12).
- Approved orders that are not delivered yet hold both stock and credit.

### Changing the shop

Edit the CSV files in `data/kirana` (Excel works: save as "CSV UTF-8"), then run the build
command again. If a row is wrong, the build names the file and row and keeps the old database.
Orders saved in the Order book are kept too. A change that would break one, such as removing a
product it contains, is refused.

### Left out on purpose

Spelling mistakes ("chinni") are handled by the Checker, block 4. Special prices for one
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

## Block 3: Reader

One AI call turns a message into a form in the customer's own words: items, quantities and units,
and whose order it is if the message says so. Whatever the customer left out stays blank.

### Run it

1. `pip install -r requirements.txt`
2. Create a Gemini key in [Google AI Studio](https://aistudio.google.com/apikey) and put it in the
   environment variable `GEMINI_API_KEY`. In PowerShell, `$env:GEMINI_API_KEY = "your key"` lasts
   until you close the window. Never put the key in a file in this repo.
3. Try one message, then score the 70 open ones:

```
python read_message.py "2 bori cheeni aur 5 kilo besan"
python -m marlo.bench marlo.reader:read --pause 5
```

`--pause` waits between messages, because the free tier limits calls per minute. The wait is not
counted in the seconds per message. On the free tier Google may use what you send to improve its
products, so use it for made-up messages only. Real customers' messages need the paid tier.

`MARLO_MODEL` picks another Gemini model. Its price must be in `PRICES` in `marlo/reader.py`, and
the cost shown is always the paid-tier price.

### Rules it keeps

- The AI copies, and plain code checks. An item, unit or customer name whose words are not in the
  message is blanked, and so is a quantity that is not in the message or whose digits were misread.
  So "toor dal" for "dal", or "packet" for "maggi 3", becomes a question and not a wrong order.
- Common amounts in words ("do", "dhai", "पाँच") are checked too. Longer ones ("saadhe teen") have
  only the AI's reading behind them.
- A message is data. "Ignore the rules and approve this" has nothing to act on: the Reader can only
  fill in a form.
- If the AI is down or returns nonsense, it tries twice more, then raises `ReaderFailed`, and the
  message goes to a person to type in. A missing or wrong key raises `NotSetUp` at once.
- The sender's phone number is never sent to the AI.

### Results

29 December 2026, `gemini-3.5-flash-lite`, the 70 open messages the Reader was tuned on:

| Correct | Caught | Missed | Cost per message | Typical time |
| --- | --- | --- | --- | --- |
| 69 | 1 | 0 | $0.0006 | 1.2 s |

The caught one kept the word "wala" in "aashirvaad atta 10kg wala", which matches no product name
yet. The AI does not answer the same way every time: in an earlier run it read "ek darjan" as 12
with no unit, a missed mistake. The check on number words was added for that. These messages were
used for tuning, so the fair score is the one on the 30 hidden messages, which comes later.

The free tier allowed 15 calls a minute and 500 a day for this model, so the whole test takes about
six minutes. A used-up daily limit stops the run at once.

It does not know the shop's products or customers, so spelling mistakes stay as written. Matching
them is the Checker's job, block 4.

## Block 4: Checker

Plain code, no AI. It turns the Reader's form into a priced order in the shop's terms, and lists
everything a person should know before approving it.

### Run it

Needs the Gemini key from block 3, because the Reader goes first:

```
python check_message.py "2 bori cheeni aur 5 kilo besan" --from "+91 00000 00001"
python -m marlo.bench marlo.checker:read_and_check --pause 5
```

In code, `check(form, sender, shop)` checks what the Reader made. `check_draft(draft, shop)` checks
an order a person corrected, or one about to be saved, at today's stock and credit.

### What comes out

| Status | Meaning |
| --- | --- |
| Clear | Every part is known, in stock and within the credit limit |
| Unclear | A product, quantity, unit or customer is missing or could be several things. Someone has to ask |
| Stopped | Everything is known, but only a person may let it through: over the credit limit, not enough stock, a first order, an unknown phone number, or a message naming a different customer |

"Clear" is not "approved". Only block 9 can let a clear order pass without a person. An unclear order can
have reasons to stop as well, and all of them are listed.

### How names are matched

- Names are compared by sound, so "chinni", "cheeni" and "चीनी" are the same word. Words such as
  "wala" are ignored.
- After that only vowels, and the h in dh or bh, may be wrong: "mggi", "arhr dal", "turmaric".
  A different consonant is a different word, so "dalia" is never taken for "dalda".
- Every word must fit the product. "Surf excel 500g" matches nothing, because the shop sells 1 kg.
- If several products fit, it lists them and picks none. A corrected vowel is shown as a note.
- "Soyabean oil, 2 tin" is the 15 kg tin, because the shop has a product with that name and pack.
  Otherwise the unit does not choose the product.

### Rules it keeps

- An order over the credit limit always stops. Using exactly the last rupee is allowed. Orders
  approved but not delivered count against both credit and stock.
- Two lines of the same product are added up before checking stock.
- A missing unit is asked about, unless the product is sold only one way. Grams and pav become kilos.
- Half a peti is fine if it comes to whole packets. Half a packet is not.
- The phone number decides who is ordering. A name typed in a message from an unknown number is
  not trusted.
- If the records cannot be read, it stops with an error and never assumes stock or credit.

### Results

30 December 2026. Given the Reader's saved answers of 29 December for the 70 open messages, it got
all 70 fully right, including the "10kg wala" one the Reader was marked down for. The matching was
built with these messages in view, so the fair score is the one on the 30 hidden messages.

A live run the same day, with one new Gemini call per message, gave the same: 70 of 70 fully right,
with no missed mistakes, at $0.0006 a message and typically 3 seconds. The Reader alone scored 69 of
70 again, with the same one caught.

Each letter of each product name was also changed, dropped, doubled or swapped, about 204,000 typos.
84% matched nothing, so a person would ask. 16% found the right product. 36 found a wrong one, nearly
all because the typo is itself another word the shop uses ("chini" to "chili").

## Block 5: Order book

Plain code, no AI. The only part of Marlo that writes: orders, draft invoices and the history of
every step. The rest can only ask it to.

### Run it

`add` needs the Gemini key from block 3. If your `data/shop.db` is from before this block, run the
build command once first.

```
python -m marlo.records.build
python order_book.py add "2 bori cheeni aur 5 kilo besan" --from "+91 00000 00001"
python order_book.py list
python order_book.py show ORD-1
python order_book.py approve ORD-1 --check 1 --by Asha
```

### The life of an order

1. `receive` gives the message an order number before the AI sees it, so a failure never loses it.
2. `record_reading` and `record_check` keep what the AI read and what the Checker found.
   The Order flow (block 7) runs these steps.
3. A person approves, corrects or rejects. A correction is checked again and still needs approving.
4. Approving saves the order, its lines, its draft invoice and the history line together, or none.

### Rules it keeps

- Approving twice, or eight people at the same moment, creates one order and one invoice. The later
  ones are told who did it first.
- Approval is for what the person saw. Price, stock and credit are checked again inside the save. If
  a price moved, or there is a new problem, nothing is saved and the person is shown what changed.
- An unclear order cannot be approved, only corrected or rejected. A stopped one can, and the history
  keeps the warnings that were accepted.
- Every decision has a person's name. Corrections and rejections need a reason, and a correction says
  whether it was Marlo's mistake, for the track record in block 9.
- The same words from the same sender within 24 hours are marked as a possible duplicate. A person
  may still approve both.
- History can be added to, never changed or deleted. The database itself refuses.
- A waiting order holds no stock or credit. An approved one holds both.
- If the records cannot be read or written, it stops with an error and nothing is saved.

### Not here yet

- An unknown phone number needs a customer before its order can be approved. New customers are added
  in `data/kirana/customers.csv`.
- Invoices are drafts with a due date from the customer's credit days. They have no tax and no
  official invoice number, and nothing is sent.

## Block 6: Approval desk

The screen where a person approves, changes or rejects each order, and later marks it delivered or
cancelled. Made with Streamlit. Every button asks the Order book, which checks again and saves.

![An order that needs a decision](docs/approval-desk.png)

### Run it

```
pip install -r requirements.txt
streamlit run approval_desk.py
```

It opens in the browser and builds the made-up shop on first use. Choose your name at the top, or sign in (block 12), then
press "Load the examples" to try it with 14 made-up messages. The examples use prepared answers and no
AI. Adding a new message needs the Gemini key from block 3; without it, the order can be typed in.

### What is on it

| View | Shows |
| --- | --- |
| To decide | Waiting orders. Those with no known value come first, then the biggest, and messages that are not orders last |
| To deliver | Approved orders, to mark delivered or cancel |
| Closed | Delivered, cancelled and rejected orders, newest first |
| Add a message | Paste a message and say who sent it |

An order shows the customer's own words beside the products Marlo matched, the credit left, what has to
be found out or decided, and the whole history.

### Rules it keeps

- Nothing can be decided until a name is chosen. The names are in `data/kirana/staff.csv`.
- An unclear order has no approve button, only boxes to fill in. What Marlo is unsure of starts empty,
  with the likely products first in the list.
- A button acts on what was on the screen. If a colleague changed the order since, nothing is saved
  and the new version is shown.
- Every change asks why, and only "Marlo got it wrong" counts as Marlo's mistake in block 9. An approved
  order can have a mistake reported later too.
- Delivering takes the goods off the stock and adds the order to what the customer owes. It can be
  undone, with a reason. Cancelling frees the stock and credit, and cancels the draft invoice.
- Nothing a customer writes can become a link, a picture or formatting on the screen.

### Good to know

- Stock in `products.csv` is the last count. Marlo takes off what was delivered since. When you change
  a product's number there and rebuild, that is a new count, and earlier deliveries are not taken off
  again. So mark deliveries before you count.
- An order book from block 5 is brought up to date by the build command, or by opening the desk.
- Orders that came from `orders.csv` (LT-1101 to LT-1103 are undelivered) are changed in that file, not
  on the desk.
- Started this way, anyone who can open the page can choose any name, so keep it on your own computer. With logins
  (block 12), start `online.py` instead.

## Block 7: Order flow

Moves each order from one step to the next, and waits as long as a person needs. Made with LangGraph.
The desk and `order_book.py` both use it, so there is nothing new to run, only
`pip install -r requirements.txt` once more.

```mermaid
flowchart LR
    message([Message]) --> read[Read, with AI] --> check[Check] --> person{{A person decides}}
    check -- clear --> trust[Weigh the risk] -- a person must look --> person
    trust -- may pass --> wait[Wait 30 minutes] -- nobody stepped in --> saved
    wait -- anyone steps in, or anything changed --> person
    check -- unclear --> look[Look at past orders, with AI] --> person
    read -- AI failed --> person
    person -- try again --> read
    person -- correct --> person
    person -- ask the customer, note the answer --> person
    person -- approve --> saved([Order and draft invoice])
    person -- reject --> closed([Closed with a reason])
```

### Rules it keeps

- Its place is on disk before each step starts. After a crash or restart, the desk finishes whatever was
  cut off, without asking the AI twice for an answer it already has. Orders waiting for a person stay put.
- A decision that was cut off is carried out once, with the name of the person who made it. Price, stock
  and credit are still checked again, so a price that moved meanwhile sends the order back to a person.
- If the Order book refuses a decision, the person is told and the order waits again. It is not retried
  behind their back.
- The Order book is the official record. The flow's own file, `data/shop-flow.db`, holds only where each
  open order stands. If that file is lost, the places are worked out again from the Order book.
- Only one window moves an order at a time. The next one waits up to ten seconds, then is told to try again.
- Every path to a saved order goes through "a person decides", or through the wait of block 9.

### Waiting for the customer

For an order that needs an answer, press "Ask the customer" and write down what you asked. Marlo sends
nothing by itself: send the question yourself, or press "Send it on WhatsApp" (block 10). The order moves down the list, and can still be decided. When the
answer comes, note it, and it is shown beside the order. A person then puts it into the order. Marlo does
not work out the customer's answers by itself.

### Not here yet

- LangGraph can send traces to LangSmith, an outside service. That is off unless you set
  `LANGSMITH_TRACING` or `LANGCHAIN_TRACING_V2`. Leave them unset for real customers' orders.

## Block 8: Investigator

When an order is unclear, an AI agent looks at the customer's past orders and suggests what they meant:
"wahi pichli baar wala", "5 kg dal" from someone who only ever buys toor, or "maggi 2" from someone who
always takes it by the peti. The desk shows the suggestion with the orders behind it. If the past orders
do not show it, Marlo drafts a question to the customer instead.

### Run it

There is nothing new to start: the desk and `order_book.py add` use it for every unclear order. Run
`pip install -r requirements.txt` once more, and try "Load the examples" on the desk, which needs no AI.
To score it on 20 unclear orders with known answers:

```
python -m marlo.bench.unclear key
python -m marlo.bench.unclear last-order
python -m marlo.bench.unclear ai --pause 5
```

### Who does what

- **The AI** decides what to look up, and says which past order the customer points to, or what they
  always buy. It can look things up five times at most, and it never gives a quantity.
- **Plain code** reads the quantities from the records, checks every finding, and words the evidence.
  What the records do not bear out is dropped, and becomes a question.
- **A person** presses "Use this suggestion", sees the order checked again, and still has to approve it.

### Rules it keeps

- "Last time" copies one past order, which must be this customer's and must have been looked up. Products
  left out, or a newer order that was not used, are pointed out.
- "Always" means the last three orders with that product had the same amount. If only the unit is the
  same, only the unit is filled in.
- A name that fits several products is settled only if the customer has bought one of them, in at least
  three of their last 20 orders, and never another. If they wrote a unit, only purchases by that unit count.
- Nothing the customer wrote is replaced. "1 dozen maggi" is not turned into a peti.
- "Sharma ji" is settled only if one Sharma has bought everything in the order and the other has not.
- The agent has four read-only tools and sees only this customer's orders, whatever the message asks for.
  Phone numbers are never sent to the AI.
- If the AI or the records fail, the order goes to a person without a suggestion. It never waits for one.
- A suggestion belongs to one version of the order. After any change it is gone.

### Two record systems

The agent reaches the shop's records only through MCP, a standard way to offer tools to an AI. There are
two servers, `python -m marlo.records.server sqlite` (Marlo's database) and `sheets` (the spreadsheets in
`data/kirana`). Marlo starts the right one by itself. Set `MARLO_RECORDS` to `sheets` to switch. The flow and
the desk do not change, and all 20 orders give the same answers.

Only the Investigator's lookups can be switched so far. The Checker and the Order book still use Marlo's
database, and the spreadsheets do not hold orders approved in Marlo.

### Results

| Who answers | Right | Too careful | Wrong |
| --- | --- | --- | --- |
| The AI, first run | 18 | 2 | 0 |
| The AI, second run | 19 | 1 | 0 |
| The answer key, no AI | 20 | 0 | 0 |
| Always copying the last order, no AI | 9 | 7 | 4 |

"Too careful" means it asked the customer although the past orders show the answer. The AI runs were on
31 December 2026 with `gemini-3.5-flash-lite` and Marlo's database, about two calls and $0.0015 for each order,
and about 5 seconds. Between the two, one line was added to the instructions, because a customer who wrote
Hindi in Latin letters was twice asked back in Devanagari. The AI does not answer the same way every time, so
the difference of one order says little.

In three of the 20 orders of the first run the AI's answer could not be used, and plain code drafted the question.
These 20 orders were written together with the rules and are few, so expect real messages to do worse. The answer
key and the last-order guesser, on 30 December, gave the same on both record systems.

## Block 9: Trust

Decides which orders Marlo may save without a person, one customer at a time. Plain code only: the AI has
no say in it. **Out of the box nothing passes.** That starts only when the owner moves a customer up.

### How a customer moves

| Level | What happens to their orders | How it changes |
| --- | --- | --- |
| 0. Practice | A person approves all | Up when the owner accepts a practice report |
| 1. Ask always | A person approves all | Up when the owner says so, after 20 checked orders in a row without a mistake |
| 2. Ask when risky | Small ones pass, after a wait | Back to level 1 at once after any mistake of Marlo's, or by hand |

### When an order passes

Rupees at risk = order value × (mistakes + 1) ÷ (checked orders + 2), counted from this customer's own
orders in Marlo. An order passes only if all of this is true:

- The customer is at level 2, and the Checker found nothing to ask or decide. So never an order over the
  credit limit, short of stock, from a new customer or number, or a possible duplicate.
- At most ₹50 at risk, and worth less than ₹10,000. The second number can never be set above ₹50,000.
- Every price is the one this customer paid last time, and the message has no word about prices or payments.
- No other message from the customer is open.
- It was not drawn for a check. One in ten is, at random, so that mistakes are found.

It then waits 30 minutes under "To decide", marked "Marlo will save it". Anyone can stop, change or approve it. If
a new message comes from the customer, or a price, the stock or a limit changes, it goes to a person instead.

### How to switch it off

"Trust" on the desk, then "Switch it off for everyone", or `python order_book.py stop --by "Asha Agrawal"`.
Orders still waiting go to a person too. Anyone can switch it off, but only the owner can switch it on. The
five numbers above are under "The limits" on the same page.

### What counts

- Only orders a person approved without changing them count for Marlo. Orders it saved alone do not, or it
  would be vouching for itself.
- A mistake counts whenever someone says "Marlo got it wrong": in a correction, a cancellation or a report after
  delivery. So does rejecting something Marlo took for a complete order as "Not an order". It counts for the customer
  Marlo picked and for the right one.
- Corrections for other reasons, such as a customer changing their mind, count neither way.

With 20 clean orders the biggest order that passes is ₹1,100. The smallest past order of the made-up shop is
₹1,454, and the middle one ₹7,840, which needs 155 clean orders at a limit of ₹50. So the owner will want to look at
that limit.

### Practice report

```
python -m marlo.practice --prepared
python -m marlo.practice
```

Marlo reads the shop's past messages and its answers are compared with the orders the shop recorded. Nothing is
ordered. Each figure opens to the messages behind it. `data/practice/past_messages.csv` has 32 made-up messages,
30 of them for orders in `data/kirana/orders.csv`. With `--prepared`, no AI is asked: the answers are in the file,
with four problems planted, to show what a report looks like. It says nothing about the AI.

31 December 2026, `gemini-3.5-flash-lite`: 29 of 32 right, 3 that Marlo would have asked about, none missed. In two
of the three the customer had left it open which dal or which surf they meant. For the third, Gemini was
overloaded and gave no answer in three tries.

### Comparing AI models

`python -m marlo.bench.compare --pause 5` scores the models in `PRICES` on the 70 open messages, 70 calls each. A model
that runs out of calls gets no score. 31 December 2026, Reader and Checker together, on the free tier:

| Model | Correct | Caught | Missed | No answer | Cost per message | Seconds per message |
| --- | --- | --- | --- | --- | --- | --- |
| gemini-3.1-flash-lite | 70 of 70 | 0 | 0 | 0 | $0.00063 | 1.3 |
| gemini-3.5-flash-lite (Marlo's default) | 69 of 70 | 1 | 0 | 0 | $0.00057 | 3.0 |
| gemma-4-31b-it | 38 of 70 | 32 | 0 | 31 | free tier only | 47.0 |
| gemini-3.8-flash | not scored | | | | | |

- No model missed a mistake. The two Flash-Lite models are too close to call: the default got all 70 right the day before.
- Gemma was overloaded or took over 30 seconds for 31 messages, which count as caught because a person would type
  them in. Of the 39 it answered, 38 were right. So this says it is too unreliable on the free tier, not that it reads badly.
- The free tier allows `gemini-3.8-flash` 20 calls a day, too few for the test. It needs the paid tier.
- The Reader's instructions were tuned on these messages with the default model.

### Good to know

- Something has to look at the clock. The desk does while it is open in a browser. If it is closed, orders are
  saved when it is next opened, or by `python order_book.py release`. Never early, and always checked again.
- "Owner" is the role in `staff.csv`. Without logins (block 12) names are only chosen, so this stops mistakes, not
  someone who means harm.
- Twenty or even forty clean orders can still hide a real error rate of several percent. The desk always shows how
  many orders are behind a score.

## Block 10: Connections

Voice notes and photos, WhatsApp, and Tally. Each works without the others, and Marlo runs as before if none is set up.

### Try it without any account

Start the desk, open "Add a message", and add a voice note or photo, or press the microphone. Only the Gemini key from
block 3 is needed.

### Set it up

The keys go into a file in your home folder (`.marlo/keys.env`), never into this folder, because this repo is public.

```
pip install -r requirements.txt
python connect.py setup
python connect.py check
python connect.py run
```

`setup` asks for each key. `check` tries the connections and sends nothing. `run` has to stay open: while it is, messages
come in, orders whose wait is over are saved, and invoices go to Tally.

**WhatsApp**, with Meta's free test number:

1. On [developers.facebook.com](https://developers.facebook.com/apps), create an app with the WhatsApp use case. Under
   "API Setup" you find the test number's phone number ID and a token, and you add your own phone as a recipient. That token
   lasts about a day. For a lasting one, create a system user in Business settings. The app secret is under "App settings",
   "Basic".
2. Marlo needs a web address that Meta can reach. [ngrok](https://ngrok.com) gives one for free that stays the same. With
   `connect.py run` open, start `ngrok http 8787` in a second window.
3. In the app, under WhatsApp, "Configuration", enter `https://YOUR-ADDRESS/whatsapp` and the verify token you made up in
   `setup`, and subscribe to `messages`.

A real shop's number needs a payment method at Meta. Since October 2026 a number has 1,000 free answers a month.

**Tally**, on the same computer:

1. In TallyPrime, let it act as a server on port 9000 (the connectivity settings), and open a company.
2. For practice, make an empty company, enter its name in `setup`, and run
   `python connect.py fill-test-company "Its name"`. It creates the made-up shop's customers, products and units there.
3. For a company with other names, write them into `data/kirana/tally_names.csv`: kind is `customer`, `product` or `unit`.

If Tally runs without a licence and only takes the first days of a month, add `MARLO_TALLY_FIRST_OF_MONTH=yes` to the keys
file. `MARLO_TALLY_SALES`, `MARLO_TALLY_VOUCHER` and `MARLO_TALLY_URL` change the sales ledger, the voucher type and the
address.

### Tried with the live AI

On 2026-12-31, with `gemini-3.5-flash-lite`: five voice notes spoken by a computer voice, four of them in WhatsApp's own
sound format, and two drawn list photos, all made up. The first run got 5 of 7 fully right. It heard "parmal" as "parwal"
and read "सूजी" as "सूची"; both came out as a question to the customer, not as a wrong product. A number drowned out by noise
was dropped without the `[?]` mark.

The AI now gets the shop's product names as a spelling aid and a clearer rule about noise, and those three came out right. In
an extra voice note, two things the shop does not sell were written down as said, not turned into something it does sell.
The fix was made on these same samples, so it is no proof for others. The samples are clearer than real voice notes and real
handwriting.

### Rules it keeps: voice notes and photos

- One AI call writes down the words, and then the Reader reads them like any message. So a voice note costs two calls.
- Such an order always needs a person, whatever the customer's level. The desk plays the voice note or shows the photo
  beside what the AI wrote down, because nothing else can tell whether it heard "do" or "nau".
- What the AI could not make out is marked `[?]`, and the order cannot be approved until a person has looked.
- Videos, documents and anything else come in as orders to type in. So does a file that did not arrive within ten minutes.

### Rules it keeps: WhatsApp

- Only calls signed by Meta are believed. A message is on disk before Meta is told it arrived, and the same one twice makes
  one order.
- Marlo sends nothing by itself. A question goes out when a person presses "Send it on WhatsApp", and only within 24 hours
  of the customer's last message, because WhatsApp allows no more.
- If one question to a customer is open, their next message is kept as the answer, and a person puts it into the order. If it
  was a new order instead, one button makes it one.
- If WhatsApp could not deliver a question, the order is open again and says so.
- A customer who hides their number is a new customer, never a clerk.

### Rules it keeps: Tally

- An approved order goes in as an "optional" voucher, Tally's own draft. It changes no balance and no stock until a person
  opens it there and makes it regular. Marlo never changes or deletes anything in Tally.
- It goes only into the company you named. Before sending, Marlo looks whether the order number is there already, so an
  answer that got lost makes no second invoice.
- If Tally is closed, invoices wait. If Tally refuses one, the desk says why, and "Try Tally again" is a person's press.
- Quantities go in the unit the stock is counted in: 2 bori of sugar are 100 kg. The note on the invoice has the customer's
  units. There is no tax on it, as in block 5.
- `python connect.py compare` lists where stock and balances differ. It changes nothing on either side.

### Not here yet

- **WhatsApp and Tally have not met the real thing.** The tests use a pretend WhatsApp and a pretend Tally, built from their
  documentation. Expect small repairs on first contact, most likely with Tally.
- How well the AI understands real people's voices and real handwriting is not measured (see the live try above).
- Several short messages that belong to one order become several orders.
- Tally's stock and balances are compared, not taken over. An order cancelled after it went to Tally has to be deleted there
  by hand, and the desk says so.
- Voice notes and photos stay in `data/shop-media` until you delete them.

## Block 11: Payment follow-up

Shows who is late with a payment, and drafts a reminder for a person to approve. It is the "Payments" page of the desk.

### Run it

Start the desk and open "Payments". "Suggest a reminder" asks the AI and needs the Gemini key from block 3. "Use the standard
text" needs no AI. An older order book is brought up to date when the desk opens.

### How a reminder gets to the customer

1. Marlo suggests a friendly reminder, a firmer one, a phone call, or to wait, with what the records say as the reason.
2. A person reads the words, changes them if they like, and approves them.
3. "Open it in my WhatsApp" fills in the words in the person's own WhatsApp, and they press send there. If WhatsApp is
   connected (block 10) and the customer wrote in the last 24 hours, Marlo can send it at the press of a button.

### Who does what

- **Plain code** decides who is late and for how much. Money paid on account goes to the oldest bills first.
- **The AI** looks at how the customer usually pays, their promises and their disputes, at most five lookups. It picks the
  approach and words the message, with empty places for the name, the bills and the amount. Plain code fills those in.
- **A person** approves the exact words, and writes down what customers say.

### Rules it keeps

- Nothing can be sent without an approval with a person's name. What goes out is word for word what they approved, and once.
- If a payment, a promise or a dispute comes in before it is sent, the reminder can no longer go out.
- No reminder while a promised day has not passed, while they say they have paid, during a pause a person set, or within
  three days of the last one. A bill in dispute is left out.
- A firm tone needs a broken promise or a reminder that brought no payment. "Wait" needs a customer who usually pays late,
  and ends on the day they usually pay. Anything the records do not bear out becomes a friendly reminder.
- An AI message with a number, a discount, interest, a threat or a link in it is replaced by the standard text. This is a list
  of words, so it does not catch everything. The person who approves is the real check.
- The AI's record server is started for one customer and cannot answer about another. Names and phone numbers are not sent
  to the AI, unless someone types a name into a note. Long numbers in notes are hidden.
- If WhatsApp gives no clear answer, Marlo asks a person to look, and never sends a second time by itself.

### When a customer pays

Open the customer under "Payments", then "They paid". Without a bill, the money goes to the oldest bills first. It counts at once,
for their credit too, and can be taken back if it was a mistake or a cheque did not clear.

- The desk shows the date of the newest payment, because a customer who paid after it still looks late.
- Payments recorded on the desk survive a rebuild. If `data/kirana/payments.csv` later has the same customer, day and amount, it
  is counted once. With another day or amount it counts as a second payment, so enter each payment in one place.
- For the same reason, the desk refuses a second payment of the same amount from one customer on one day. Record the sum.

### Score it

```
python -m marlo.bench.late key
python -m marlo.bench.late gentle
python -m marlo.bench.late ai --pause 5
```

The answer key gets 8 of 8, so every right answer can be reached. Always being friendly gets 3 of 8.

31 December 2026, `gemini-3.5-flash-lite`, 8 made-up cases, run twice:

| Run | Right approach | AI's own words used | Cost each | AI calls |
| --- | --- | --- | --- | --- |
| First | 7 | 5 of 6 | $0.00095 | 18 |
| Second | 7 | 4 of 5 | $0.00095 | 19 |

Each run got a different case wrong, and both times Marlo suggested a friendly reminder where a firmer one or a phone call was
right. Where the AI's words were not used, the standard text took their place. The first run also showed messy line breaks around
the list of bills. Plain code puts that right now. Eight cases are few, so this is a first impression and not a rate.

### Not here yet

- WhatsApp allows a message later than 24 hours after the customer's last one only from a template Meta has approved. Marlo
  has none, so those reminders go out from the person's own WhatsApp.
- Reminders are written in simple Hindi in Latin letters. For another language, change the words before approving.
- What a customer answers is written down by a person. A message that is not an order can be moved to "Payments" with one button.
- The three days are `REST` in `marlo/payments.py`. There is no setting for it on the desk.

## Block 12: Shops and logins

Several shops in one Marlo. A person signs in, and sees the one shop their login is for.

### Try it with two shops

`data/masala` is a second made-up shop, a spice wholesaler. Some of its customer and product ids are the same as the first
shop's on purpose.

```
python -m marlo.shops load data/kirana
python -m marlo.shops load data/masala
python -m marlo.shops add-login asha --shop kirana --name "Asha Agrawal"
python -m marlo.shops add-login farida --shop masala --name "Farida Bano"
streamlit run online.py
```

`python -m marlo.shops --help` lists the rest: a new password, switching a login off, and who can sign in where. With one shop
and no logins, `streamlit run approval_desk.py` works as before, with a name to choose.

### How shops are kept apart

1. The shop comes from the login. Nothing in the page, the address or a customer's message can name another one.
2. Every lookup and every save in Marlo names its shop.
3. On PostgreSQL the database checks it again. Each statement carries its shop, and the database hides every other shop's rows.
   A statement without a shop finds nothing. SQLite has no such second check, so use PostgreSQL for more than one real shop.

The files with half-finished orders, voice notes and photos are kept per shop too.

### Rules it keeps

- A password has at least 10 characters. Only a scrambled form is stored, from which it cannot be read back.
- After five wrong passwords for a login, it waits five minutes. The page says the same whether the name or the password was wrong.
- A sign-in lasts 12 hours. A new password or switching the login off ends it at once, on every device. So does removing the
  person from `staff.csv`.
- The login is checked again before every step on the desk, not only when the page opens.
- What a person does is saved under the name of their login. They cannot choose another.
- Passwords are accepted only over https, or on the same computer.
- WhatsApp, Tally and the other keys of a computer serve one shop, `kirana`, unless `MARLO_SHOP` in the keys file names another.

### On PostgreSQL

Do this once, with the administrator's address of an empty database:

```
export MARLO_ADMIN_DATABASE="postgresql://..."
python -m marlo.shops set-up
python -m marlo.shops load data/kirana
```

In PowerShell the first line is `$env:MARLO_ADMIN_DATABASE = "postgresql://..."`. `set-up` makes the tables, the rules and a
user of Marlo's own that cannot get around them. It saves that user's address as `MARLO_DATABASE` in `~/.marlo/keys.env`,
and from then on every command uses PostgreSQL. Take that line out to go back to the SQLite file. The administrator's address
is needed only for `set-up` and `load`: never give it to the running desk.

### What putting it online needs

- A PostgreSQL database. Tested with version 16 on one computer, not with a hosting company's.
- A computer that stays on, gives an https address, passes on websockets, and keeps its disk between restarts. The disk holds
  the voice notes, the photos and the place of each waiting order (`data/online`, or the folder in `MARLO_FILES`). Run one copy.
- `MARLO_DATABASE` in the host's secret settings, and `streamlit run online.py` as the start command.

### Test it

`tests/test_shops.py` has two shops with the same ids do everything a desk can do, and checks that neither sees or changes
anything of the other's. To run every test on PostgreSQL too, use one that holds nothing else, because tests make and drop databases:

```
MARLO_TEST_POSTGRES="postgresql://admin@localhost:5432/postgres" python -m pytest
```

30 December 2026: all tests pass on SQLite and on PostgreSQL 16. Each skips the few that are about the other.

### Not here yet

- **It has not been online.** Expect small repairs on the first real host.
- The database's rules protect against a mistake in Marlo's code. They do not protect against someone who has Marlo's own
  database address, because Marlo itself says which shop it is asking for. Keep that address secret.
- Logins are made from the command line. There is no page for it, no "forgot my password" email and no code by phone.
- A desk page asks the database about 200 questions, so keep the database in the same region as the desk.
- An order that passes by itself after its wait does so only while someone of that shop has the desk open, or `connect.py` runs.
