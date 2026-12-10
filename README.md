# parchi

**Turn WhatsApp order messages into structured cash-on-delivery orders.** It reads Roman Urdu, English and Urdu. It reports what is still missing and drafts the Roman Urdu confirmation message sellers send before booking the courier.

Pakistani small sellers take most orders as free text on WhatsApp and Instagram. Someone on the team then retypes each one into a courier portal. Quantities come as words (*do*, *teen*), colours in Urdu (*kala*, *laal*), amounts as *4.5k* or *Rs 6,000/-*, and payments as *500 advance easypaisa kar diya*. The address and phone arrive on whatever line the customer felt like. `parchi` (Urdu: *slip, chit*) turns that message into the order record a booking needs:

```text
$ parchi "Salam bhai\n2 kala kurta M size\n1 dupatta laal\ntotal 4500, 500 advance easypaisa kar diya\nAli Raza\nHouse 12 St 5 G-9/2 isb 0300-1234567"
  item      2 x kurta  [black]  [M]
  item      1 x dupatta  [red]
  customer_name Ali Raza
  phones    ['+923001234567']
  total     4500
  advance   500
  payment   partial advance (easypaisa)
  cod_amount 4000
  address   House 12, Street 5, G-9/2, Islamabad  (ok)
  -> READY

Assalam o Alaikum Ali Raza! Apna order confirm karein:
- 2 x Kurta (Black, size M)
- 1 x Dupatta (Red)
Total: Rs 4,500
Advance mila: Rs 500
Delivery par dena hoga: Rs 4,000
Pata: House 12, Street 5, G-9/2, Islamabad
Phone: +923001234567
Confirm karne ke liye 1 likhein, cancel ke liye 2.
```

When something is missing or doesn't add up, the confirmation ends with the questions to ask instead of the confirm line:

```text
$ parchi "2 lawn suit @ 2500 each\ntotal 4500\nDHA Lahore"
...
Apna ghar, plot ya flat number bata dein?
Items ka hisaab Rs 5,000 banta hai, total Rs 4,500 likha hai. Sahi total kya hai?
Rider ke liye apna phone number bhej dein?
Parcel kis naam par bhejna hai?
```

## What it extracts

| Field | Handles |
|---|---|
| Items | Quantities as digits, `2x`, `x2`, `4 pcs`, words (`ek`, `do`, `teen`…), `1 dozen`/`darjan`. Several items in one line (`do lawn suit white, aur ek shawl`). A follow-on item reuses the previous name (`2 kurtay medium, 1 large`). |
| Size, colour | `M`, `XL`, `medium`, `size 42`, `40 size`. Colours in English and Roman Urdu (`kala`, `safaid`, `laal`, `neela`, `gulabi`, `surmai`…). |
| Money | Each amount is labelled by the nearest keyword: total (`total`, `bill`, `kul`), advance (`advance`, `bhej diya`, `transfer`) or delivery charge (`delivery`, `DC`, `courier`). Unit prices (`@ 1200`, `price 2999`, `bag ka price 1800`) attach to their item. All amount formats come from [raqam](https://github.com/hassaanop-commits/raqam): `4.5k`, `Rs 6,000/-`, `dhai hazar`. |
| Reconciliation | If no total is given, it is computed from qty × unit price + delivery. If the stated total disagrees with the items, the order is flagged `total_mismatch`. `cod_amount` is the total minus any advance. |
| Payment | `cod`, `prepaid (easypaisa / jazzcash / banktransfer / …)` or `partial advance (…)`. |
| Customer | `Name:` / `naam` labels, or a bare name line. |
| Phone, address | Parsed and checked with [pata](https://github.com/hassaanop-commits/pata). Islamabad sectors, DHA phases, blocks and mohallas are all understood, and an address that is incomplete for a courier becomes an issue with its own question. |

Each issue has a code and a Roman Urdu question. The codes are `missing_items`, `missing_total`, `missing_phone`, `missing_address`, `missing_name`, `total_mismatch` and `address_*`. `status` is `ready` only when there are none.

## Results

| Set | Orders fully correct | Labelled fields correct |
|---|---:|---:|
| Development ([`dev_orders.jsonl`](examples/dev_orders.jsonl)) | 12/12 | all |
| Held-out ([`heldout_orders.jsonl`](examples/heldout_orders.jsonl)), written after development, **not tuned on** | **5/10** | **52/58 (90%)** |

An order counts as fully correct only if every labelled field matches exactly: each item's quantity, name, colour and size, plus the money fields, name, city and the exact issue list. Totals, cities, payment modes and COD amounts were right in every held-out order. The misses are listed in [`heldout_results.json`](examples/heldout_results.json):

- **Item and total on one line** (`2 shalwar kameez white XL total 7000`): the total is read, but the item on that line is dropped.
- **"Delivery free"** is taken as the customer's name, because it is a short line of plain words.
- **`500g` in a product name** (`honey 500g`) loses the `500`, because it is read as an amount.
- **`1 suit 3 piece`**: the item comes out as *suit*, not *suit 3 piece*.
- **`A-21 Block 7 Gulistan-e-Johar`**: pata reads `A-21` as the block, so a house number is reported missing.

All test messages are synthetic.

## Install

```bash
pip install git+https://github.com/hassaanop-commits/parchi.git
```

This also installs its two small dependencies, [raqam](https://github.com/hassaanop-commits/raqam) and [pata](https://github.com/hassaanop-commits/pata). Both are pure Python, with no third-party packages. Python ≥ 3.10.

## Usage

```python
from parchi import parse_order

o = parse_order(message)
o.items            # [Item(qty=2, name='kurta', size='M', color='black', unit_price=None, ...), ...]
o.total, o.advance, o.delivery_charge, o.cod_amount, o.payment
o.customer_name, o.phones, o.address   # address: pata fields + 'formatted' + 'status'
o.status           # 'ready' or 'needs_info'
o.issues           # [Issue(code, message, question_ur), ...]
o.confirmation_ur()  # message to send back on WhatsApp
o.to_dict()          # everything, JSON-ready
```

```bash
parchi "2 kala kurta M\ntotal 4000\n..."      # \n separates lines
parchi --file order.txt --json                # JSON for a booking script or a webhook
parchi --bench my_orders.jsonl                # score your own labelled orders
```

The CLI exits with status 1 when an order `needs_info`, so a script can route it to a human or back to the customer.

## Where it fits

- **WhatsApp order bot:** parse every incoming order. Send `confirmation_ur()` back. Book the courier only when `status == "ready"` and the customer replies 1.
- **Back-office import:** run a day's copied chats through `--json` and push the records into the courier portal or a sheet. Only the `needs_info` orders need a person.
- **LLM agents:** use it as a deterministic first pass or a checking tool. The extracted totals and issues are reproducible, which is useful when a model's own reading of an order has to be verified.

## Limits

- It is rule-based and line-oriented. It works best when the item, money, name and address parts sit on separate lines, which is how most order messages are written. Long one-paragraph messages work, but less reliably.
- The item name is whatever remains after quantity, size, colour and filler words are removed. It isn't matched against a product catalogue. Map names to SKUs in your own code.
- It handles one order per message.

## License

MIT
