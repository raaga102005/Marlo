# Marlo build blocks

Dec 29, 2026 · Raaga

Marlo splits into 12 blocks. The first six make a working order desk you can put online, the next three make it Marlo, and the last three connect it to real shops. Each block has one job and can be tested without the blocks that come after it.

## How the blocks fit together

*Diagram: Six blocks make a working desk, the other six build around it (Marlo's blocks · 12 blocks)*

Numbers are the build order. Tinted blocks, 1 to 6, make the first working version.\
12\. Shops and logins: every shop sees only its own data\
10\. Connections · WhatsApp messages in, invoices out to Tally\
7\. Order flow: runs the steps and pauses for a person\
3\. Reader · One AI call turns a · message into a form\
4\. Checker · Matches products, then · stock, price, credit\
9\. Trust · Picks the path from · the track record\
5\. Order book · Saves once, drafts the · invoice, keeps history\
6\. Approval desk · A person approves, · corrects or rejects\
8\. Investigator · AI agent looks for · evidence, read-only\
low risk and trusted\
clear but risky\
unclear\
approved\
1\. Shop records · Products, prices, stock, credit, past orders\
11\. Payment follow-up · AI drafts reminders for a person to approve\
2\. Test bench · Scores every version of Marlo against messages with known answers

Until Trust exists, every order goes to the Approval desk. Corrections made there go back through the Checker.

## What each block does

| Block | Its one job | Goes in | Comes out | Needs |
| --- | --- | --- | --- | --- |
| 1. Shop records | Answer questions about products, prices, stock, customers, credit and past orders | A lookup | The shop’s facts, read-only | Nothing |
| 2. Test bench | Score any version of Marlo against known answers | Messages with correct orders | Fully correct orders, missed mistakes, cost, seconds | 1 |
| 3. Reader | Turn a message into an order form with one AI call | Hindi or English message | Items, quantities and units as the customer wrote them, with blanks left blank | 2 |
| 4. Checker | Match the form to real products and a real customer, then check stock, price and credit | Order form | Priced order and a list of problems | 1, 3 |
| 5. Order book | Save orders, invoice drafts and history, each exactly once | A decision and who made it | The official order and every step behind it | 4 |
| 6. Approval desk | Let a person approve, correct or reject | Orders waiting for a decision | The decision, the name and the reason | 4, 5 |
| 7. Order flow | Run the steps in order, pause, wait and resume | A new message or an answer | The order moved to its next step | 3 to 6 |
| 8. Investigator | Suggest what an unclear order means, with evidence | Unclear order | A suggestion quoting past orders, or a question for the customer | 1, 7 |
| 9. Trust | Decide which orders need a person, from the track record | Checked order, past outcomes | A path, a customer level and the practice report | 2, 5, 7 |
| 10. Connections | Carry messages and records to and from outside systems | WhatsApp messages, Tally data | Messages for the flow, invoices for Tally | 1, 3, 5, 7 |
| 11. Payment follow-up | Draft reminders for late payments | Balance and payment history | A draft a person must approve | 1, 6 |
| 12. Shops and logins | Keep each shop’s data apart | A signed-in user | Access to that shop only | 1, 5, 6 |

Only the Reader, Investigator and Payment follow-up use AI. Only the Order book writes orders and invoices, so no AI block can save or approve anything.

## Build order

| Block | First version | Finished when | Spec layer |
| --- | --- | --- | --- |
| 1. Shop records | One made-up shop in SQLite, behind plain Python functions | Every lookup the other blocks need returns the right fact | 2 |
| 2. Test bench | 100 made-up messages, 30 kept hidden, and the scoring code | It scores a deliberately bad reader correctly | 1 and 4 |
| 3. Reader | Typed text, Gemini | The 70 open messages are scored | 1 |
| 4. Checker | Product nicknames, units, stock, price, credit | An order over the credit limit always stops | 1 and 2 |
| 5. Order book | Orders, items, events, draft invoice | Approving twice creates one order and one invoice | 2 |
| 6. Approval desk | Streamlit, made-up data only | The app and test report are online | 1 |
| **Milestone: apply for internships** |  |  |  |
| 7. Order flow | LangGraph replaces the simple straight run | An order survives a restart while it waits | 2 |
| 8. Investigator | Agent, two MCP record servers | 20 unclear orders are scored, and swapping the shop’s records changes nothing in the flow | 3 |
| 9. Trust | Practice report, rupees at risk, levels, comparison of three AI models | A missed mistake sends a customer back to level 1 | 4 |
| **Milestone: show it to a wholesaler** |  |  |  |
| 10. Connections | Voice and photos into the Reader, then WhatsApp, then Tally | A voice note becomes a draft invoice | 5 |
| 11. Payment follow-up | Agent that only drafts | No draft leaves without a person | 5 |
| 12. Shops and logins | PostgreSQL, permissions | A test proves one shop cannot read another’s data | 6 |

## Where this differs from the spec’s layers

- **Records come first, not in layer 2.** “2 bori cheeni” has no correct answer until there is a product list to match it to, so the 100 tests need a shop behind them.
- **Testing is its own block, built before the Reader.** The spec tests in layer 1 and builds the practice report and model comparison in layer 4. All three compare Marlo’s answer with a known answer, so they share one scoring engine.
- **Matching gets a home.** The spec goes from reading to checking and never says what turns the customer’s words into a real product. The Checker does it with plain code, and it is where much of the Hindi and English difficulty will show up.
- **Saving is separate from the flow.** The Order book works before LangGraph arrives, and LangGraph can be replaced without touching the records.
- **Layer 5 is split up.** Voice and photos extend the Reader, WhatsApp and Tally are outside connections, and the payment agent is a separate product with its own trigger.

The cost is that the internship milestone needs SQLite and basic checks as well as the Reader, so it comes a little later than the spec’s layer 1. In return, the demo shows a message becoming a checked, saved order.

## Gaps in the spec, and what I suggest

The first two change how Marlo behaves for the shop. The rest have a safe default that we can use unless you object.

| Gap | Why it matters | Suggestion | Block |
| --- | --- | --- | --- |
| A ₹50 risk limit passes almost nothing | After 20 clean orders it passes orders below ₹1,100, and a ₹10,000 order needs about 200 clean orders | Tune the limit and the cost of a mistake on practice results before promising automatic orders | 9 |
| The ₹50,000 rule breaks with a long record | After about 1,000 clean orders, a ₹50,000 order falls under ₹50 at risk and passes, which fails the spec’s own test | Add a fixed order value that always needs a person | 9 |
| “Unclear” is never defined | It decides which orders reach the Investigator, and the AI must not judge itself | Plain code calls an order unclear when a needed field is blank, or a name matches no product or several | 4 |
| No path for the customer’s answer | The Investigator can draft a question, but nothing waits for the reply or joins it to the order | Add a “waiting for customer” state; the clerk sends the question by hand until WhatsApp works | 7 |
| No way to report a mistake after saving | A missed mistake lowers trust, but most are found after delivery | Add “report a mistake” to saved orders | 6 |
| Not every correction is Marlo’s fault | A customer changing their mind would lower trust | Ask for a reason with every correction and count only Marlo’s mistakes | 6, 9 |
| “Similar orders” is undefined | The chance of a mistake depends on it | Start with all past orders from the same customer | 9 |
| The 30-minute wait is missing from the diagram | It is unclear whether the order is saved before or after the wait | Hold the order, then check stock again and save | 7 |
| Approved orders do not reduce stock | Two orders could claim the same last bag | Count approved orders against available stock | 1, 5 |
| Invoices are in step 6 but built in layer 5 | An early test already expects one invoice | Draft invoices inside Marlo from block 5, and send them to Tally in block 10 | 5, 10 |
| Logins come last, but history needs names | “Who approved it” means nothing without a user | Pick a name from a list at first, and add a real login before any real shop’s data goes online | 6, 12 |
| Tables have no shop column | Adding it in layer 6 means changing every table | Put a shop ID in every table from block 1 | 1 |
| Messages that are not orders | Greetings and price questions will arrive | The Reader may answer “not an order”, and a person sees it | 3 |

## Start here

Block 1 is the made-up shop: its products with Hindi and English nicknames, units, prices, stock, customers with credit limits, and past orders. What kind of wholesaler it is shapes the 100 test messages. I suggest a grocery (kirana) wholesaler, because its orders mix loose weights, sacks and branded packs.
