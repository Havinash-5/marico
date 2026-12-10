# Marico retailer voice agent

A local prototype that simulates outbound retailer calls using the supplied Marico Excel workbook. The AI starts the call and the person at the microphone speaks as the retailer. The agent verifies identity, recommends products, validates stock and prices, and produces a confirmed order JSON for downstream integration.

## Run the project

Use Python 3.10 or later. Keep `Marico_Synthetic_Data.xlsx` alongside `app.py`.

1. Open a terminal in the project folder. Set up voice once. These commands install Faster Whisper in the project environment and download the Whisper Small model, which is about 486 MB. [Faster Whisper](https://github.com/SYSTRAN/faster-whisper) · [Whisper Small model](https://huggingface.co/Systran/faster-whisper-small/tree/main)

   ```bash
   python3 -m venv .venv
   .venv/bin/python -m pip install -r requirements-voice.txt
   .venv/bin/python app.py prepare-voice
   ```

2. Start the server from the same environment.

   ```bash
   .venv/bin/python app.py
   ```

   On Windows, run `python -m venv .venv` and use `.venv\Scripts\python.exe` in the remaining commands. If Python cannot find `Asia/Kolkata`, install `tzdata` in that environment.

3. Open the [AI outbound call](http://127.0.0.1:8000) in Chrome and allow microphone access when prompted. Marico AI selects an eligible retailer, displays the synthetic contact ID, and starts the simulated call automatically.
4. Speak as the retailer. A short pause sends your reply for transcription. The AI speaks its response and listens again. If Chrome requires a user gesture to play audio, click the call window once. **End call** hangs up.

The AI dashboard shows the synthetic retailer contact, conversation, draft order, and call records. You can select a different retailer after the current call ends. Confirmed orders have a JSON download link. For a repeatable demo, open [the Modern Kirana Store call](http://127.0.0.1:8000/?retailer=R002). The simulator advances to a preferred calling window when an automatic demo call falls outside eligible hours, and displays the demo time. Pass an IST date and time in the URL to reproduce scheduled scenarios. For example, [start R002 at 18:55 IST](http://127.0.0.1:8000/?retailer=R002&at=2026-12-10T18%3A55).

The live screen uses local eSpeak NG playback when the shared library is installed and falls back to the browser’s available voice. The microphone records through Web Audio, and transcription runs locally after model setup. [AudioWorklet](https://developer.mozilla.org/en-US/docs/Web/API/AudioWorklet) · [eSpeak NG](https://github.com/espeak-ng/espeak-ng)

If Chrome has already blocked the microphone, open the site controls beside the address bar, allow **Microphone**, and reload the page. If the microphone cannot be found, check that the operating system has a working input device selected. [Browser microphone permissions](https://developer.mozilla.org/en-US/docs/Web/API/MediaDevices/getUserMedia)

The server creates `var/marico.sqlite3` on first run. It stores drafts, orders, stock, retailer flags, callbacks, complaints, escalations, market insights, pending requirements, and call logs. An interrupted call leaves its draft in the database. Open its call log under **Call records** to inspect it. An interrupted draft requires a new conversation and explicit confirmation before an order can be placed. To run a fresh demo while keeping existing records, use a new database path.

```bash
.venv/bin/python app.py --db var/fresh-demo.sqlite3 --port 8001
```

### Call language

Greetings, voice recognition, replies, and sales handoffs use English for every retailer. Voice runs locally with the installed Whisper model.

## Demonstrate an order

Open the [Modern Kirana Store (R002) call](http://127.0.0.1:8000/?retailer=R002), whose calling window is 17:00–19:00 IST. Sharma Traders (R001) is marked Do Not Call in the supplied data and is intentionally blocked.

| Retailer reply | What to expect |
| --- | --- |
| `Yes, this is Modern Kirana Store.` | The agent verifies the retailer and introduces Marico. |
| `Yes, I am available` | The agent asks what is running low or whether the retailer wants suggestions. |
| `Please send me Parachute Coconut Oil 500 ml, 10 bottles` | The agent adds 10 units at ₹176 each using the D001 stock snapshot. |
| `Make it 50 more` | The agent asks whether the total should be 50 or whether 50 should be added. |
| `15 in total` | The agent changes the draft to 15 units and reads the complete revised summary for ₹2,640. |
| `This is the final order` | The agent stores the confirmed order, deducts stock, and ends the call. Click **Download confirmed order**. |

Other flows to try in a fresh demo database

- **Recommendations.** After the stock question, say `Please suggest products`. The agent offers in-stock historical products one at a time and checks whether you want more after three offers. Ask `How many bottles should I order?` to hear a quantity estimate. An affirmative reply is required to add the suggested quantity.
- **Callback and opt-out.** Start R002 at 18:55 IST and reply `Yes` followed by `Please call back after ten minutes`. At 19:05, the callback becomes the first eligible call. Open the dashboard at that simulated time to let the AI select the callback. Saying `Please don't call me again` updates the contact preference and cancels pending callbacks. A refusal such as `No thanks` leaves the calling preference as it was.
- **Restock follow-up.** After verifying R002, say `Please send me four units of Livon Serum 100 ml`. The D001 snapshot has zero units. Decline the available 50 ml alternative and agree to be contacted when the original product is back. The requirement is stored separately from orders. Run the stock command below against the same database, then start the ready follow-up in the retailer's calling window. The retailer must confirm that they still want the product and approve the new order.
- **Sales representative.** Ask to speak to a sales representative with no sales desk available. The agent will log the escalation and ask if you want a callback. To try a live transfer, open **Sales desk** in a second tab, select **Available for transfers**, then request a representative in the call and select **Join call** on the sales desk. Both sides speak through their microphones. The handoff includes retailer context, recent requests, the reason, and draft lines.
- **Incorrect order.** Say `Last time I ordered 20 bottles, but I received only 15`, then identify the product when asked. The agent records the issue and asks whether you want to continue ordering. You can also report a wrong product, late delivery, or damaged packaging.
- **Disconnected call.** Add an item and close the call tab before confirming. The call log shows the saved draft and a disconnected outcome. If the retailer is quiet, the agent checks once before ending an unanswered call.

```bash
.venv/bin/python app.py restock D001 P012 20
```

## How it works

```mermaid
flowchart LR
  R[Retailer microphone] --> B[AI outbound screen and automatic voice capture]
  B --> A[Local Python server]
  A --> T[English speech recognition]
  T --> L[English call interpretation]
  A --> L
  L --> C[Call state and order validation]
  C --> S[(SQLite inventory and records)]
  W[Marico Excel workbook] --> C
  C --> B
  B --> V[Local voice playback]
  S --> D[Sales desk and order JSON]
```

| File | Responsibility |
| --- | --- |
| `app.py` | Local HTTP API, simulated calls, sales desk routing, and stock update command |
| `marico/data.py` | Workbook import, contact eligibility, stock, preferences, and atomic checkout |
| `marico/call.py` | Identity and call routing, recommendations, pending clarifications, and order readback |
| `marico/replenishment.py` | Historical recommendation ranking and quantity estimates |
| `marico/interpret.py` | SKU, pack size, quantity, and callback time interpretation |
| `marico/speech.py` | Local microphone transcription and spoken audio |
| `marico/language.py` | English call prompts and text normalization |
| `static/` | Browser call simulator, microphone and voice controls, and sales desk |

- **Calling priority.** Check Do Not Call, the contact, and the preferred calling window before starting a call in English. Due callbacks lead the queue by scheduled time, followed by consented restock follow-ups with available inventory. Ordinary calls rank by days since the retailer's latest workbook or confirmed purchase divided by their purchase frequency. For example, 18 days on a 15-day cycle scores 1.2. The score ranks otherwise eligible calls.
- **Product recommendations.** Ask about current stock first. Take a direct request when the retailer knows what they need. Otherwise rank historical products by elapsed days relative to an estimated purchase cycle, with preferred brands as a tie-breaker. The cycle blends the retailer's typical purchase frequency and the historical purchase size at the SKU's monthly purchase rate. Offer three available products initially and continue only if invited. Use the workbook's opportunity label to make one available cross-sell, larger-pack upsell, or replenishment offer. Prior purchases can qualify.
- **Quantity recommendations.** Estimate cycle demand from average monthly units multiplied by the purchase frequency and divided by 30. Average that estimate with the last order quantity when both are known, round up, and subtract any retailer-reported units on hand. Cap the recommendation at the assigned distributor's available stock. If there is insufficient evidence for a valid quantity or the result is below MOQ, ask the retailer. Applying a recommendation requires approval.
- **Stock and checkout.** Stock is checked by distributor and SKU before a recommendation, on draft changes, and again at checkout. The backend validates whole sellable units and MOQ. Past-order quantities and total-volume requests require clarification or confirmation before adding. Each line uses the workbook's distributor billing price. The final summary reads the SKU, units, billing price, line total, and grand total. Changes require a fresh summary and explicit approval. SQLite commits the order and inventory deductions together. Retrying the same order key cannot deduct stock twice.
- **Pending requirements.** If the retailer accepts a reduced quantity, only those units enter the draft. The unavailable balance is recorded upon permission to contact the retailer. A restock notification does not place an order. A new confirmation is required after inventory is replenished.
- **Structured records.** SQLite stores confirmed orders and line items, drafts, callbacks, complaints, escalations, market insights, pending requirements, and call logs. Logs include duration, outcomes, and the latest retailer response. Order exports include confirmation status and totals in integer paise. MRP is a catalog reference. Product answers use the workbook's available facts.

## Verify the workflows

Run the regression checks with Python's standard library.

```bash
python3 -m unittest discover -s tests -v
```

## Business impact and production roadmap

Track identity-verified calls, order conversion per verified call, average confirmed order value, additional SKU adoption, average handling time, and cost per confirmed order. Compare these with a human-led baseline by retailer segment, language, and distributor. Use repeat ordering, complaint resolution, and callback completion to measure retailer experience alongside sales.

For **5 lakh outlets per day**, an eight-hour calling period averages about 17 call starts per second. If 40% of calls fall in the same two-hour window, that window would require about 28 starts per second and about 3,334 concurrent calls at an assumed two-minute average channel occupancy. Retries, ringing time, language mix, and human transfers change the required capacity. Measure these in a pilot before sizing a rollout.

A production deployment would use consent-based telephony, a durable time-zone-aware scheduling queue, shared call state, and independent voice workers. Integrate live distributor stock and order submission through an authenticated OMS API with idempotency keys. Connect complaint and sales handoffs to the appropriate distribution and CRM queues, with delivery and resolution tracking. Load-test concentrated calling windows and failover, and evaluate English speech accuracy and order correctness before rollout.
