"""Call policy and order state machine. All state changes are server-side."""
import re
import sqlite3
from datetime import date
from threading import RLock
from time import monotonic
from uuid import uuid4

from .data import CROSS_SELL, PriceChanged, rupees
from .language import CALL_LANGUAGE, PHRASES, clean
from .replenishment import BATCH_SIZE, preferred_brands, proposed_quantity, ranked_history
from .interpret import (BOX, FINAL, NO, PACK, REFUSAL, YES, amount, callback_time, confirms_retailer, find_skus,
                        bulk_options, quantities, size_keys)

WRONG = re.compile(r"wrong (?:number|retailer|store)|not (?:us|the right|this is|sharma|our store)|number does not belong|^no[, ]+(?:this is|you have|you've|we are|i am)")
DNC = re.compile(
    r"\b(?:do not|don't|never) (?:ever )?(?:call|contact)(?: (?:me|us))? (?:again|anymore|in the future)\b"
    r"|\b(?:stop calling|remove (?:me|us) from (?:your |the )?(?:call|contact)|do not call list)\b"
    r"|^(?:please )?(?:do not|don't|never) call (?:me|us)[.!]*$"
)
HUMAN = re.compile(r"sales (?:rep(?:resentative)?|person|officer|executive)|human (?:agent|representative)|salesman")
COMPETITOR = re.compile(r"(?:another|other|different|competitor) (?:company|brand|supplier|distributor)|(?:ordered|bought) from (?:a )?competitor")
CANCEL = re.compile(r"\b(?:cancel|drop|forget) (?:my |the |this )?(?:whole |entire )?order\b|\bcancel everything\b|\b(?:i(?:'ll| will) )?cancel[.!]?$|(?:won't|will not) (?:buy|order).*(?:discount|price)")
EXTRA = re.compile(r"\b(?:more|additional|extra|increase|add)\b")
CALLBACK = re.compile(r"\b(?:call (?:me |us )?(?:back|later)|ring (?:me |us )?back|call (?:(?:me|us) )?(?:at|in|after|tomorrow)|busy|not now|in a meeting|i(?:'ll| will) call)\b")
CALLBACK_REFUSED = re.compile(
    r"\b(?:no need to|don't|do not) (?:call|ring)(?: (?:me|us))? (?:back|later|after|in|at|tomorrow)\b"
)
DONE = re.compile(r"^(?:that's (?:all|it)|nothing else|(?:no )?no more(?: items)?|(?:show|read|review|give me) (?:the |my )?(?:order|summary)|finalize(?: the order)?|checkout|done|no other products)[.!]*$")
STOCKED = re.compile(r"already (?:have|got) (?:enough )?stock|stocked up|(?:have|got) enough stock|don't need (?:any )?stock")
STOP = re.compile(r"(?:not|no longer|won't|will not) (?:be )?order(?:ing)?(?: from (?:you|marico))? (?:anymore|again)|no longer order from|stopped ordering from")
COMPLAINT = re.compile(r"complaint|damaged|packaging|delivered late|delivery (?:was )?late|(?:order|delivery) (?:was |arrived |came )?(?:delayed|late|wrong)|(?:wrong|missing|incorrect) (?:items?|quantity|products?)"
                       r"|\b(?:received|got) (?:only|just) \d+|\bordered\b.*\bbut\b.*\b(?:received|got|delivered)\b"
                       r"|\b(?:received|got|delivered) (?:a )?(?:different|wrong|incorrect) "
                       r"(?:items?|sku|products?)\b|\bwrong (?:number of|amount)\b"
                       r"|\b(?:received|got|delivered)\b.*\binstead of\b")
PRICE = re.compile(r"\b(?:price|prices|cost|how much)\b")
READY = re.compile(
    r"\b(?:(?:i|we) (?:want to|would like to|can|will)|(?:i|we)'d like to|let's|you can) "
    r"(?:order|(?:place|make|give|take) (?:(?:an|the|my|our) )?order)\b"
)
AVAILABLE = re.compile(
    r"^(?:(?:yes|yeah|yep|sure|okay|ok)[,. ]+)?(?:(?:i am|i'm|we are|we're) )?"
    r"(?:available|free|ready)(?: (?:now|right now|at the moment))?"
    r"(?: to (?:talk|speak|order|(?:place|give|take|make) (?:(?:an?|the|my) )?order))?"
    r"(?: (?:now|right now))?(?:[, ]+(?:thanks|thank you|sir|please))?[.!]*$"
)
UNAVAILABLE = re.compile(
    r"\b(?:not (?:available|free|ready)|unavailable|"
    r"(?:can't|cannot) (?:talk|speak|order|place (?:(?:an|the|my) )?order)|"
    r"now is not (?:a )?(?:good|convenient) time)\b"
)
DIFFERENT = re.compile(r"\b(?:change|add|remove|make (?:it|that)|increase|reduce|decrease|replace)\b")
SUGGEST = re.compile(r"\b(?:suggest|recommend|recommendations?|not sure|unsure|don't know|based on (?:my |our )?history)\b")
QUANTITY_HELP = re.compile(r"\b(?:how many .*should i (?:order|buy|take)|how much .*should i (?:order|buy|take)|"
                           r"(?:recommend|suggest) (?:a |the )?quantity|what quantity .*recommend)\b")
END_CALL = re.compile(r"\b(?:goodbye|end (?:the |this )?(?:call|conversation)|hang up|got to go|have to go|"
                      r"i(?:'d| would) like to end|please stop (?:the call|talking)|leave me alone|(?:i am|i'm) not interested(?: in continuing)?|i (?:do not|don't) want to (?:continue|place an order))\b|"
                      r"^(?:bye(?: bye)?|thank you,? bye|no thanks,? bye)[.!]*$")
CONTINUE_SALES = re.compile(r"^(?:yes[, ]+)?(?:let's |please )?(?:continue|continue ordering|continue with (?:my|the) order)[.!]*$")



class Call:
    def __init__(self, data, retailer, now, followup=None, representative_available=None, source="replenishment"):
        self.data = data
        self.retailer = retailer
        self.now = now
        self.started = now
        self.started_clock = monotonic()
        self.ended_clock = None
        self.simulated = False
        self.source = source
        self.outcomes = set()
        self.draft_status = "open"
        self.id = uuid4().hex[:16]
        self.state = "identity"
        self.cart = {}
        self.pending = None
        self.queued = []
        self.profile = data.retailers[retailer]
        self.preferences = data.preferences[retailer]
        self.history = data.purchases(retailer, now)
        self.suggestions = ranked_history(self.history, self.preferences, data.catalog, now.date())
        self.recommendation_mode = False
        self.suggestions_left = BATCH_SIZE
        self.retail_stock = {}
        self.representative_available = representative_available or (lambda _call: False)
        self.review_prices = None
        self.silences = 0
        self.callback_reason = None
        self.identity_request = None
        self.identity_attempts = 0
        self.escalation = None
        self.focus = None
        self.last_ordered = None
        self.cross_offered = False
        self.discount_count = 0
        self.discount_forward = False
        self.discounts_from = None
        self.competitor = {}
        self.complaint_from = None
        self.order = None
        self.transfer = None
        self.followup = followup
        self.stocks_to_review = []
        self.frames = []
        self.transcript = []
        self.revision = 0
        self.lock = RLock()
        name = data.retailers[retailer]["Retailer_Name"]
        self.message("agent", PHRASES["greeting"].format(retailer=name))

    def message(self, role, text):
        self.transcript.append({"role": role, "text": text, "language": CALL_LANGUAGE})
        self.revision += 1

    def say(self, key, **args):
        self.frames.append((key, args))

    def close(self, phrase=None, outcome=None):
        if outcome:
            self.outcomes.add(outcome)
        if self.state.startswith("competitor") and self.competitor:
            self.record_competitor(self.now)
        if not self.outcomes:
            self.outcomes.add("no_order")
        if phrase:
            self.say(phrase)
        self.state = "ended"
        self.ended_clock = monotonic()
        if self.draft_status == "open":
            self.draft_status = "ended"

    def persist(self):
        self.data.save_call(self.snapshot(), self.now, self.started, self.source, self.outcomes, self.draft_status)

    def append_reply(self):
        if self.frames:
            reply = " ".join(PHRASES[key].format(**args) for key, args in self.frames)
            self.message("agent", reply)

    def disconnect(self, now):
        self.now = now
        self.draft_status = "interrupted"
        self.close(outcome="disconnected")
        self.message("system", "The call disconnected. Any draft was saved.")

    def snapshot(self):
        return {
            "id": self.id, "retailer": self.retailer,
            "state": self.state, "language": CALL_LANGUAGE, "revision": self.revision,
            "transcript": list(self.transcript), "cart": self.data.lines(self.cart),
            "order": self.order, "transfer": self.transfer, "outcomes": sorted(self.outcomes),
            "duration_seconds": round((self.ended_clock or monotonic()) - self.started_clock),
        }

    def turn(self, utterance, now, *, unclear=False, silence=False):
        if self.state == "ended":
            raise ValueError("This call has ended.")
        self.now = now
        self.frames = []
        raw = utterance.strip()
        if self.state == "transferred" and (unclear or silence or not raw):
            return
        if silence or (not raw and not unclear):
            self.silences += 1
            if self.silences >= 2:
                self.draft_status = "interrupted"
                self.close("silent_end", "disconnected" if self.cart else "no_response")
            else:
                self.say("hear")
        elif unclear:
            self.silences = 0
            if self.state == "identity":
                self.retry_identity()
            elif self.pending:
                self.prompt_pending()
            else:
                self.say("repeat")
        else:
            self.silences = 0
            text = quantities(clean(raw)).strip(" ,")
            self.message("retailer", raw)
            self.route(text, raw, now)
        self.append_reply()

    def retry_identity(self):
        self.identity_attempts += 1
        if self.identity_attempts >= 4:
            self.close("identity_unverified", "identity_unverified")
        else:
            key = "identity" if self.identity_attempts == 1 else "identity_yes_no"
            self.say(key, retailer=self.profile["Retailer_Name"])

    def route(self, text, raw, now):
        yes, no = bool(YES.fullmatch(text)), bool(NO.fullmatch(text))
        if DNC.search(text):
            self.data.flag(self.retailer, "do_not_call", now, {"call_id": self.id})
            self.close("dnc", "do_not_call")
            return
        if END_CALL.search(text):
            self.close("bye", "no_order")
            return
        if self.state == "transferred":
            return
        if self.state == "identity":
            name = self.data.retailers[self.retailer]["Retailer_Name"]
            if WRONG.search(text) or re.fullmatch(r"no[.!]*", text):
                self.data.flag(self.retailer, "wrong_number", now, {"call_id": self.id})
                self.close("wrong", "wrong_number")
            elif no:
                self.close("bye", "no_order")
            elif confirms_retailer(text, name):
                self.state = "availability"
                request = text if self.is_order_request(text) else self.identity_request
                if request:
                    self.state = "catalog"
                    self.identity_request = None
                    self.process_request(re.sub(r"^yes[, ]+", "", request), now)
                else:
                    self.say("intro")
            else:
                if self.is_order_request(text):
                    self.identity_request = text
                self.retry_identity()
            return
        if HUMAN.search(text) and (self.state == "discount" or re.search(
            r"\b(?:speak|talk|transfer|connect|human|only|get me|want|call)\b", text
        ) or HUMAN.fullmatch(text)):
            self.handoff(now, raw)
            return
        if self.state == "promotion":
            if yes or re.search(r"\b(?:call|contact|notify|inform) (?:me|us)\b", text) and not no:
                self.data.record("promotion_opt_in", self.retailer, now, {"call_id": self.id}, "pending")
                self.close("bye")
            elif no:
                self.close("bye")
            else:
                self.say("clear_choice")
            return
        if CANCEL.search(text):
            self.pending = None
            self.queued.clear()
            self.cart.clear()
            self.draft_status = "cancelled"
            self.outcomes.add("order_cancelled")
            self.state = "promotion"
            self.data.record("order_cancelled", self.retailer, now, {"call_id": self.id, "reason": raw})
            self.say("cancel")
            return
        if CALLBACK_REFUSED.search(text):
            if self.state in ("availability", "callback", "escalation_callback") and not READY.search(text):
                self.close("bye")
            elif self.state == "availability":
                self.start_requirements()
            else:
                self.resume()
            return
        if self.state == "escalation_callback":
            if no or re.search(r"\b(?:i will|i'll) (?:call|contact)\b", text):
                self.close("bye")
                return
            if yes or callback_time(text, now) is not None or CALLBACK.search(text):
                self.state = "callback"
            else:
                self.say("rep_unavailable")
                return
        if self.state == "callback" or CALLBACK.search(text) or (
            self.state == "availability" and (UNAVAILABLE.search(text) or
                re.match(r"^(?:in|after) \d+ (?:minutes?|hours?)\b", text))
        ):
            due = callback_time(text, now)
            if due:
                self.data.record("callback", self.retailer, now,
                                 {"due": due.isoformat(), "request": raw, "call_id": self.id,
                                  "reason": self.callback_reason or "retailer_requested",
                                  "escalation_id": self.escalation}, "pending")
                self.outcomes.add("callback_scheduled")
                self.say("callback", when=due.strftime("%d %b, %H:%M IST"))
                self.close()
            elif self.state == "callback" and no:
                self.close("bye")
            else:
                self.state = "callback"
                self.say("when")
            return
        if self.state == "complaint":
            self.save_complaint(now, text, raw, declined=no or bool(REFUSAL.search(text)))
            return
        if self.state == "after_complaint":
            if no or re.search(r"\b(?:address|resolve|handle|fix)\b.*\bfirst\b", text):
                self.close("bye")
            elif yes or CONTINUE_SALES.fullmatch(text):
                self.state = self.complaint_from
                self.complaint_from = None
                self.resume()
            elif find_skus(text, self.data.catalog) and re.search(r"\b(?:add|send|order|make|give)\b", text):
                self.state = self.complaint_from
                self.complaint_from = None
                self.process_request(text, now)
            else:
                self.say("continue_after_issue")
            return
        if COMPLAINT.search(text):
            self.start_complaint(text, raw)
            return
        if self.state.startswith("competitor"):
            self.ask_competitor(text, raw, now, no)
            return
        if COMPETITOR.search(text) and self.state in ("availability", "requirements", "items", "catalog"):
            self.state = "competitor_why"
            self.competitor = {"context": raw}
            self.collect_competitor(text)
            self.say("why")
            return
        if STOP.search(text):
            self.close("stop")
            return
        if STOCKED.search(text):
            self.recommendation_mode = False
            self.cross_offered = True
            self.pending = None
            if self.cart:
                self.summary()
            else:
                self.close("stocked", "stock_sufficient")
            return
        if self.state == "discount":
            if self.discount_forward and yes:
                self.data.record("sales_request", self.retailer, now, self.sales_context("Additional discount requested"), "pending")
                self.outcomes.add("human_escalation")
                self.state = self.discounts_from
                self.say("forward")
                self.resume()
                return
            if yes or no or FINAL.fullmatch(text):
                self.state = self.discounts_from
                self.resume()
                return
        if re.search(r"\b(?:discount|lower price|better price|special offer)\b", text):
            if self.state != "discount":
                self.discounts_from = self.state
            self.state = "discount"
            self.discount_count += 1
            self.discount_forward = self.discount_count > 1 or bool(re.search(r"\b(?:must|insist|need a discount)\b", text))
            self.say("insist" if self.discount_forward else "discount")
            return
        if self.state == "discount":
            self.state = self.discounts_from
        if self.product_enquiry(text):
            return
        if self.state == "review" and (FINAL.fullmatch(text) or re.fullmatch(
            r"(?:yes|correct|yes[, ]+correct|that's correct|go ahead|(?:yes[, ]+)?(?:please )?proceed)"
            r"(?:[, ]+please(?: do)?)?[.!]*", text
        )):
            self.place(now)
            return
        if self.state == "review" and no:
            self.say("product")
            self.state = "edit"
            return
        if DONE.fullmatch(text) and self.pending and self.pending.get("revalidating"):
            self.prompt_pending()
            return
        if DONE.fullmatch(text) and not self.cart and self.state == "catalog":
            self.close("bye")
            return
        if DONE.fullmatch(text) or (FINAL.fullmatch(text) and self.cart and self.pending is None):
            self.pending = None
            self.queued.clear()
            self.suggestions.clear()
            self.recommendation_mode = False
            self.offer_cross() if not self.cross_offered else self.summary()
            return
        matches = find_skus(text, self.data.catalog)
        current = self.pending.get("sku") if self.pending else self.focus
        if on_hand := re.search(r"\b(?:have|got|stock is) (?:only )?(\d+)\b[^.!?;]{0,100}?\b(?:left|on hand|in stock)\b", text):
            if sku := (matches[0] if len(matches) == 1 else current if not matches else None):
                self.retail_stock[sku] = int(on_hand[1])
                if not QUANTITY_HELP.search(text):
                    self.focus = sku
                    self.pending = {"kind": "quantity", "sku": sku}
                    self.prompt_pending()
                    return
        if QUANTITY_HELP.search(text) or (
            self.pending and self.pending["kind"] in ("offer", "quantity") and SUGGEST.search(text)
        ):
            sku = matches[0] if len(matches) == 1 else current if not matches else None
            if sku:
                self.recommend_quantity(sku, now)
            else:
                self.say("product")
            return
        if self.state == "availability" and (yes or AVAILABLE.fullmatch(text) or READY.search(text)) and not matches:
            self.start_requirements()
            return
        if self.state in ("requirements", "suggest_more") and (yes or SUGGEST.search(text)) and not matches:
            self.state = "items"
            self.recommendation_mode = True
            self.suggestions_left = BATCH_SIZE
            self.advance()
            return
        if self.state == "suggest_more" and no or re.search(r"\b(?:no more|no further|don't want (?:any )?(?:more|further)) (?:recommendations|suggestions)\b", text):
            self.stop_recommendations()
            return
        if self.pending and self.pending["kind"] == "offer" and self.last_ordered in self.cart and re.match(
            r"^(?:actually[, ]+)?(?:let's )?(?:make (?:it|that)|change it|increase it|reduce it|decrease it|add (?:some|a few|a couple|\d+) more)\b", text
        ) and not matches:
            self.recommendation_mode = False
            self.process_request(text, now)
            return
        if not self.pending and not self.focus and re.search(r"\bsame as (?:the )?last time\b", text):
            previous = self.data.previous_order_skus(self.retailer, now)
            if len(previous) == 1:
                self.order_phrase(text, now, fallback=next(iter(previous)))
                return
        if self.pending and self.handle_pending(text, now, yes, no):
            return
        if self.state in ("availability", "requirements", "catalog") and no and not self.cart:
            self.close("bye")
            return
        if matches or find_skus(PACK.sub("", text), self.data.catalog) or DIFFERENT.search(text) or (
            self.focus and (amount(text) is not None or re.search(r"\bsame as (?:the )?(?:last time|previous order)\b", text))
        ):
            self.process_request(text, now)
        elif no and self.state in ("items", "edit", "catalog"):
            self.offer_cross() if self.cart else self.close("bye")
        elif yes and self.state in ("catalog", "edit", "items"):
            self.say("product")
        else:
            self.resume()

    def is_order_request(self, text):
        return bool(re.search(r"\b(?:send|add|give|order|i want|i would like)\b", text) and find_skus(
            PACK.sub("", text), self.data.catalog
        ))

    def ask_competitor(self, text, raw, now, no):
        step = self.state.split("_", 1)[1]
        if no or REFUSAL.search(text):
            self.say("competitor_done")
            self.finish_competitor(now)
            return
        self.collect_competitor(text)
        if step == "why":
            self.competitor["reason"] = raw
            if "discount" in text and not self.competitor.get("discount"):
                self.state = "competitor_discount"
                self.say("competitor_discount")
                return
        elif step == "discount":
            if re.search(r"\d", text):
                self.competitor.setdefault("discount", raw)
                self.state = "competitor_orders"
                self.say("competitor_orders")
                return
        elif (count := re.search(r"\b(\d+)\b", text)):
            self.competitor["order_count"] = int(count[1])
        self.say("thanks")
        self.finish_competitor(now)

    def collect_competitor(self, text):
        for field, pattern in {
            "competitor_brand": r"\b(?:competitor brand|brand|supplier) (?:called |named )?([a-z][a-z0-9 .&-]*?)(?=,|[.!]?$| (?:gave|offered|because|for|at|charged|was)\b)",
            "discount": r"\b(\d+(?:\.\d+)?\s*(?:%|percent))",
            "quantity": r"\b(?:bought|purchased|ordered) (\d+) (?:bottles?|units?|pieces?|packs?)\b",
            "reason": r"\bbecause (.+?)[.!]*$",
        }.items():
            if match := re.search(pattern, text):
                self.competitor[field] = int(match[1]) if field == "quantity" else match[1].strip()
        if not self.competitor.get("reason") and "better offer" in text:
            self.competitor["reason"] = "better offer"

    def record_competitor(self, now):
        payload = {key: self.competitor.get(key) for key in
                   ("competitor_brand", "discount", "quantity", "reason", "order_count", "context")}
        if payload["competitor_brand"] in ("loyalty", "availability", "from", "gave", "offered"):
            payload["competitor_brand"] = None
        payload.update({"call_id": self.id, "retailer_id": self.retailer})
        self.data.record("competitor_insight", self.retailer, now, payload)
        self.competitor = {}

    def finish_competitor(self, now):
        self.record_competitor(now)
        self.state = "catalog"
        self.say("catalog")

    def start_complaint(self, text, raw):
        categories = (
            ("incorrect_quantity", r"quantity|ordered \d+.*but.*(?:received|got) (?:only |just )?\d+|(?:received|got) (?:only|just) \d+|wrong number of"),
            ("wrong_product", r"wrong (?:item|product|sku)|(?:different|incorrect) (?:items?|products?|sku)|instead of|ordered.*but.*(?:received|got)"),
            ("late_delivery", r"late|delayed"),
            ("packaging", r"packaging|damaged"),
        )
        category = next((kind for kind, pattern in categories if re.search(pattern, text)), "previous_order")
        self.complaint_from = {"state": self.state, "category": category, "initial": raw, "text": text}
        self.state = "complaint"
        if category == "late_delivery":
            self.save_complaint(self.now, "", "")
            return
        fields = {
            "incorrect_quantity": "which product was affected, and the ordered and received quantities if you haven't already shared them",
            "wrong_product": "which product you ordered and which product you received",
            "packaging": "which products were damaged",
            "previous_order": "which products were affected and what went wrong",
        }
        self.say("complaint_question", fields=fields[category])

    def save_complaint(self, now, text, raw, declined=False):
        complaint = self.complaint_from
        combined = complaint["text"] + " " + ("" if declined else text)
        skus = list(dict.fromkeys(find_skus(complaint["text"], self.data.catalog) +
                                  find_skus(text if not declined else "", self.data.catalog)))
        ordered = re.search(r"\b(?:ordered|requested|expected) (\d+)\b", combined)
        received = re.search(r"\b(?:received|got|delivered) (?:only |just )?(\d+)\b", combined)
        self.data.record("distribution_complaint", self.retailer, now, {
            "category": complaint["category"], "details": complaint["initial"], "call_id": self.id,
            "retailer_id": self.retailer, "distributor_id": self.profile["Distributor_ID"],
            "affected_skus": skus, "affected_products": [self.data.label(sku) for sku in skus],
            "retailer_details": raw if not declined else None,
            "ordered_quantity": int(ordered[1]) if ordered else None,
            "received_quantity": int(received[1]) if received else None,
        })
        self.outcomes.add("complaint_registered")
        self.complaint_from = complaint["state"]
        self.state = "after_complaint"
        self.say("issue_saved")
        self.say("continue_after_issue")

    def sales_context(self, reason):
        latest = [message["text"] for message in self.transcript if message["role"] == "retailer"][-4:]
        return {
            "call_id": self.id, "reason": reason,
            "retailer": {key: value for key, value in self.profile.items() if key != "Preferred_Language"},
            "preferences": {key: value for key, value in self.preferences.items() if key != "Preferred_Language"},
            "language": "English",
            "distribution": {"id": self.profile["Distributor_ID"], "stock": {
                sku: self.data.stock(self.retailer, sku) for sku in self.data.catalog}},
            "product_catalog": list(self.data.catalog.values()),
            "draft_order": self.data.lines(self.cart),
            "conversation_summary": {"recent_retailer_requests": latest, "state": self.state,
                                     "last_product": self.data.label(self.focus) if self.focus else None,
                                     "outcomes": sorted(self.outcomes)},
        }

    def handoff(self, now, reason):
        available = self.representative_available(self.id)
        self.escalation = self.data.record(
            "live_transfer" if available else "human_escalation", self.retailer, now,
            self.sales_context(reason), "waiting" if available else "open",
        )
        self.outcomes.add("human_escalation")
        if available:
            self.transfer = self.escalation
            self.state = "transferred"
            self.say("waiting_transfer")
        else:
            self.callback_reason = "sales_escalation"
            self.state = "escalation_callback"
            self.say("rep_unavailable")

    def product_enquiry(self, text):
        mrp = bool(re.search(r"\bmrp\b", text))
        prices = bool(PRICE.search(text)) and not QUANTITY_HELP.search(text)
        sizes = bool(re.search(r"\b(?:what|which|available) (?:pack )?sizes|sizes (?:are )?available\b", text))
        availability = bool(re.search(r"\b(?:do you (?:have|stock|carry)|what(?:'s| is) (?:available|in stock)|"
                                      r"is .+ (?:available|in stock)|availability of)\b", text))
        facts = bool(re.search(r"\b(?:ingredients|benefits|delivery date|when (?:will|can) .*deliver)\b", text))
        catalogue = bool(re.search(r"\bwhat (?:other )?products do you (?:sell|carry|have)\b", text))
        if not any((mrp, prices, sizes, availability, facts, catalogue)):
            return False
        matches = find_skus(text, self.data.catalog)
        if not matches and self.focus:
            family = self.data.catalog[self.focus]["name"]
            matches = [sku for sku, product in self.data.catalog.items() if product["name"] == family] if sizes else [self.focus]
        if facts:
            self.say("unverified_details")
        elif catalogue:
            brands = sorted({product["brand"] for product in self.data.catalog.values()})
            self.say("catalog_list", options=", ".join(brands))
        elif not matches:
            self.say("product")
        elif mrp:
            self.say("mrp", options="; ".join(
                f"{self.data.label(sku)} (₹{rupees(self.data.catalog[sku]['mrp_paise'])})" for sku in matches
            ))
        elif prices:
            self.say("price", options="; ".join(self.data.priced(sku) for sku in matches))
        else:
            descriptions = []
            for sku in matches:
                quantity = self.data.stock(self.retailer, sku)
                status = f"{quantity} units" if quantity is not None else "availability unverified"
                descriptions.append(f"{self.data.label(sku)} ({status})")
            self.say("available", options="; ".join(descriptions))
        if self.pending:
            self.prompt_pending()
        return True

    def start_requirements(self):
        if self.followup:
            sku = self.followup["details"]["sku"]
            self.focus = sku
            self.state = "catalog"
            self.pending = {"kind": "restock_check", "sku": sku, "qty": self.followup["details"]["quantity"]}
            self.prompt_pending()
        else:
            self.state = "requirements"
            self.say("requirements")

    def recommend_quantity(self, sku, now):
        self.focus = sku
        row = self.history.get(sku, {})
        quantity = proposed_quantity(row, self.preferences, self.data.stock(self.retailer, sku),
                                     self.retail_stock.get(sku), self.data.catalog[sku]["minimum"])
        if quantity is None:
            self.pending = {"kind": "quantity", "sku": sku}
            self.say("no_quantity_estimate", product=self.data.label(sku))
        else:
            self.pending = {"kind": "recommended_quantity", "sku": sku, "qty": quantity}
            self.prompt_pending()

    def resume(self):
        if self.pending:
            self.prompt_pending()
        elif self.state == "identity":
            self.say("identity", retailer=self.profile["Retailer_Name"])
        elif self.state == "availability":
            self.say("availability_question")
        elif self.state in ("callback", "escalation_callback"):
            self.say("when" if self.state == "callback" else "rep_unavailable")
        elif self.state == "requirements":
            self.say("requirements")
        elif self.state == "review":
            self.summary()
        elif self.state == "suggest_more":
            self.say("more_suggestions")
        elif self.state == "catalog":
            self.say("catalog")
        else:
            self.say("product")

    def advance(self):
        self.pending = None
        if self.suggestions_left <= 0 and any(
            sku not in self.cart and self.can_suggest(sku) for sku in self.suggestions
        ):
            self.state = "suggest_more"
            self.say("more_suggestions")
            return
        while self.suggestions:
            sku = self.suggestions.pop(0)
            if sku in self.cart or not self.can_suggest(sku):
                continue
            self.focus = sku
            self.suggestions_left -= 1
            self.pending = {"kind": "offer", "sku": sku, "history": True}
            self.prompt_pending()
            return
        self.stop_recommendations()

    def stop_recommendations(self):
        self.pending = None
        self.recommendation_mode = False
        if self.cart:
            self.offer_cross()
        else:
            self.state = "catalog"
            self.say("nothing")

    def can_suggest(self, sku):
        return (self.data.stock(self.retailer, sku) or 0) >= self.data.catalog[sku]["minimum"]

    def next_item(self, now):
        self.pending = None
        if self.queued:
            item = self.queued.pop(0)
            self.order_phrase(item["text"], now, item["family"])
        elif self.stocks_to_review:
            sku, qty = self.stocks_to_review.pop(0)
            self.set_quantity(sku, qty, now, revalidating=True)
        elif self.state in ("edit", "review", "cross"):
            self.summary()
        elif self.recommendation_mode:
            self.advance()
        else:
            self.state = "catalog"
            self.say("nothing")

    def offer_cross(self):
        if not self.cart:
            self.state = "catalog"
            self.say("nothing")
            return
        if not self.cross_offered:
            self.cross_offered = True
            opportunity = self.preferences["Cross_Sell_Opportunity"]
            trade_up = opportunity == "Parachute 200 ml to 500 ml trade-up"
            preferred = preferred_brands(self.preferences)
            candidates = sorted(
                (sku for sku in CROSS_SELL.get(opportunity, ()) if sku not in self.cart and self.can_suggest(sku)),
                key=lambda sku: (self.data.catalog[sku]["brand"].casefold() in preferred,
                                 sku in self.history if "replenishment" in opportunity else sku not in self.history),
                reverse=True,
            )
            if candidates and (not trade_up or "P002" in self.history or "P002" in self.cart):
                sku = candidates[0]
                self.focus = sku
                self.pending = {"kind": "offer", "sku": sku, "upsell": trade_up,
                                "replenishment": "replenishment" in opportunity and sku in self.history}
                self.state = "cross"
                self.prompt_pending()
                return
        self.summary()

    def summary(self):
        self.pending = None
        if not self.cart:
            self.state = "catalog"
            self.say("no_order")
            return
        self.state = "review"
        self.say("readback")
        total = 0
        lines = self.data.lines(self.cart)
        self.review_prices = {line["sku"]: line["price_paise"] for line in lines}
        for line in lines:
            self.say("line", product=self.data.label(line["sku"]), qty=line["quantity"],
                     price=rupees(line["price_paise"]), total=rupees(line["total_paise"]))
            total += line["total_paise"]
        self.say("grand", total=rupees(total))

    def place(self, now):
        try:
            order, insufficient = self.data.checkout(self.id, self.retailer, self.cart, now, self.review_prices)
        except PriceChanged:
            self.say("changed_price")
            self.summary()
            return
        except (sqlite3.Error, ValueError):
            self.outcomes.add("technical_failure")
            self.callback_reason = "order_submission_problem"
            self.state = "escalation_callback"
            self.say("checkout_error")
            return
        if order:
            self.order = order
            self.draft_status = "confirmed"
            self.close("placed", "order_placed")
        else:
            self.say("changed_stock")
            self.state = "edit"
            self.stocks_to_review = [(sku, self.cart[sku]) for sku in insufficient]
            self.next_item(now)

    def prompt_pending(self):
        p = self.pending
        kind = p["kind"]
        sku = p.get("sku")
        product = self.data.label(sku) if sku else None
        if kind == "offer":
            if not self.can_suggest(sku):
                self.next_item(self.now)
            elif p.get("history") or p.get("replenishment"):
                row = self.history[sku]
                days = max(0, (self.now.date() - date.fromisoformat(row["Order_Date"])).days)
                self.say("next", qty=row["Last_Order_Quantity_Units"], product=product, days=days)
            elif p.get("upsell"):
                self.say("upsell", usual=self.data.label("P002"), product=self.data.priced(sku))
            else:
                self.say("cross", product=self.data.priced(sku))
        elif kind in ("pack", "alternative", "bulk", "replace_pick"):
            options = p["options"]
            if kind == "alternative":
                options = [key for key in options if self.can_suggest(key)]
                p["options"] = options
                self.say("unavailable", product=product)
                if not options:
                    self.offer_restock(sku, p["qty"], revalidating=p.get("revalidating", False))
                    return
                self.say("alternatives", options="; ".join(self.data.priced(key) for key in options))
            elif kind == "bulk":
                self.say("bulk_options", total=p["total"], options="; ".join(
                    f"{count} × {self.data.priced(key)}" for key, count in options.items()
                ))
            else:
                self.say("pack", options="; ".join(self.data.priced(key) for key in options))
        elif kind == "stock":
            current = self.cart.get(sku, 0)
            if current and p["available"] >= current and not p.get("revalidating"):
                self.say("stock_draft", product=product, current=current, available=p["available"],
                         extra=p["available"] - current)
            self.say("stock_offer", product=product, available=p["available"])
        elif kind == "restock_quantity":
            self.say("followup_quantity", product=product)
        elif kind == "restock_permission":
            self.say("followup_consent", product=product)
        elif kind == "restock_check":
            available = self.data.stock(self.retailer, sku)
            if not available:
                self.say("unknown_stock" if available is None else "unavailable", product=product)
                self.next_item(self.now)
            else:
                self.say("restock_check", product=product, quantity=f'{p["qty"]} units' if p["qty"] else "quantity to confirm",
                         available=available)
        elif kind == "box":
            self.say("boxes", product=product)
        elif kind == "ambiguous":
            self.say("ambiguous", product=product, qty=p["qty"], current=p["base"])
        elif kind == "additional":
            self.say("additional", product=product, qty=p["base"])
        elif kind == "remove":
            self.say("remove_confirm", product=product)
        elif kind == "replace_qty":
            self.say("replace_qty", old=self.data.label(p["old"]), product=product)
        elif kind == "replace":
            self.say("replace_confirm", old=self.data.label(p["old"]), product=product, qty=p["qty"])
        elif kind == "recommended_quantity":
            row = self.history[sku]
            if row.get("Average_Monthly_Quantity_Units"):
                self.say("recommend_average", qty=row["Average_Monthly_Quantity_Units"])
            self.say("recommend_quantity", product=product, last=row["Last_Order_Quantity_Units"], qty=p["qty"])
        elif kind == "minimum":
            self.say("minimum", product=product, qty=p["qty"])
        elif kind == "quantity_confirm":
            self.say("quantity_confirm", product=product, qty=p["qty"])
        elif kind == "each":
            self.say("each", qty=p["qty"])
        else:
            self.say("quantity", product=product)

    def handle_pending(self, text, now, yes, no):
        p = self.pending
        kind, sku = p["kind"], p.get("sku")
        matches = find_skus(text, self.data.catalog)
        requested = amount(text)
        if kind == "each":
            if no:
                self.next_item(now)
            else:
                parts = re.split(r"\s+and\s+|,\s*", text)
                named = [find_skus(part, self.data.catalog) for part in parts]
                if named and all(len(options) == 1 for options in named):
                    for options in named:
                        self.queued.append({"text": f"{options[0].lower()} {p['qty']} units", "family": None})
                    self.next_item(now)
                else:
                    self.prompt_pending()
            return True
        if kind in ("pack", "alternative", "bulk", "replace_pick"):
            if no:
                if kind == "alternative":
                    self.offer_restock(sku, p["qty"], revalidating=p.get("revalidating", False))
                else:
                    self.next_item(now)
                return True
            selection = find_skus(text, {key: self.data.catalog[key] for key in p["options"]})
            if not selection and (sizes := size_keys(text)):
                selection = [key for key in p["options"] if size_keys(self.data.catalog[key]["pack"].lower()) & sizes]
            if not selection and not matches and yes and len(p["options"]) == 1:
                selection = list(p["options"])
            if len(selection) == 1:
                selected = selection[0]
                self.focus = selected
                if kind == "replace_pick":
                    self.propose_replacement(p["old"], selected, requested if requested is not None else p["qty"])
                    return True
                if kind == "bulk":
                    requested = p["options"][selected]
                elif requested is None and kind == "pack":
                    requested = p.get("qty")
                if kind == "alternative" and p.get("revalidating"):
                    self.propose_replacement(sku, selected, requested, revalidating=True)
                elif requested is None:
                    self.pending = {"kind": "quantity", "sku": selected}
                    self.prompt_pending()
                else:
                    self.set_quantity(selected, requested, now)
                return True
            if matches and not selection and kind != "replace_pick" and not p.get("revalidating"):
                return False
            self.prompt_pending()
            return True
        if matches and sku not in matches and kind not in ("replace", "replace_qty"):
            if p.get("revalidating"):
                self.prompt_pending()
                return True
            return False
        if kind == "restock_quantity":
            if no:
                self.next_item(now)
            elif requested is not None and requested > 0:
                self.offer_restock(sku, requested)
            else:
                self.prompt_pending()
            return True
        if kind in ("restock_permission", "restock_check"):
            consent = yes or bool(re.fullmatch(
                r"(?:yes[, ]+)?(?:please )?(?:call|contact|notify|let) (?:me|us)(?: know)? "
                r"(?:when|if|once) .+[.!]?", text
            ))
            declined = no or bool(re.search(r"\b(?:do not|don't|no need to) (?:call|contact|notify)\b", text))
            if kind == "restock_permission" and consent and not declined:
                self.restock(sku, p["qty"], now)
            if declined or consent and kind == "restock_permission":
                if p.get("revalidating") and kind == "restock_permission":
                    self.cart.pop(sku, None)
                    self.say("removed", product=self.data.label(sku))
                self.next_item(now)
                return True
            if kind == "restock_check" and (requested is not None or yes):
                quantity = requested if requested is not None else p["qty"]
                if quantity is None:
                    self.pending = {"kind": "quantity", "sku": sku}
                    self.prompt_pending()
                else:
                    self.set_quantity(sku, quantity, now)
                return True
            self.prompt_pending()
            return True
        if no or re.search(r"\b(?:do not|don't|won't|will not) (?:want|need|take|order)\b", text):
            if kind == "stock":
                if p.get("revalidating"):
                    self.cart.pop(sku, None)
                self.offer_restock(sku, p["qty"] - self.cart.get(sku, 0))
            elif kind in ("replace", "replace_qty") and p.get("revalidating"):
                self.offer_restock(p["old"], self.cart.get(p["old"]), revalidating=True)
            else:
                self.next_item(now)
            return True
        if kind == "remove" and yes:
            self.remove_item(sku, now)
            return True
        if kind in ("recommended_quantity", "minimum", "quantity_confirm"):
            if yes:
                self.set_quantity(sku, p["qty"], now)
                return True
            if requested is not None or matches:
                self.order_phrase(text, now, fallback=sku)
                return True
        elif kind == "replace_qty" and requested is not None:
            self.propose_replacement(p["old"], sku, requested, revalidating=p.get("revalidating", False))
            return True
        elif kind == "replace" and yes:
            quantity = self.cart.get(sku, 0) + p["qty"]
            self.set_quantity(sku, quantity, now, replace_old=p["old"], revalidating=p.get("revalidating", False))
            return True
        elif kind == "offer":
            if yes:
                if not self.can_suggest(sku):
                    self.next_item(now)
                else:
                    self.pending = {"kind": "quantity", "sku": sku}
                    self.prompt_pending()
                return True
            if requested is not None or EXTRA.search(text) or PACK.search(text) or matches or "last time" in text:
                self.order_phrase(text, now, fallback=sku)
                return True
        elif kind == "stock":
            if yes or re.fullmatch(r"(?:send|give me|i'll take) (?:what you have|the available units)[.!]*", text):
                self.set_quantity(sku, p["available"], now, followup=p["qty"] - p["available"],
                                  revalidating=p.get("revalidating", False))
                return True
            if requested is not None:
                self.set_quantity(sku, requested, now, followup=max(0, p["qty"] - requested),
                                  revalidating=p.get("revalidating", False))
                return True
        elif kind == "box":
            if REFUSAL.search(text) or re.search(r"\b(?:unknown|not sure)\b", text):
                self.pending = {"kind": "quantity", "sku": sku}
                self.say("bottles", product=self.data.label(sku), unit=self.data.catalog[sku]["unit"])
            elif requested is not None and requested > 0:
                per_box = re.search(r"per (?:box|carton|case)|each (?:box|carton|case)|in a box|^\d+[.!]*$", text)
                quantity = requested * p["boxes"] if per_box else requested
                self.set_quantity(sku, p["base"] + quantity, now)
            else:
                self.prompt_pending()
            return True
        elif kind == "ambiguous":
            if re.search(r"\b(?:total|in all|altogether|first option)\b", text):
                self.set_quantity(sku, requested if requested is not None else p["qty"], now)
                return True
            if re.search(r"\b(?:additional|extra|on top|second option|add|more)\b", text):
                self.set_quantity(sku, p["base"] + (requested if requested is not None else p["qty"]), now)
                return True
        elif kind == "additional" and requested is not None:
            self.set_quantity(sku, p["base"] + requested, now)
            return True
        elif kind == "quantity":
            if matches or requested is not None or PACK.search(text) or EXTRA.search(text) or re.search(
                r"\b(?:same as last time|previous order)\b|\d", text
            ):
                self.order_phrase(text, now, fallback=sku)
                return True
        self.prompt_pending()
        return True

    def process_request(self, text, now):
        self.recommendation_mode = False
        self.pending = None
        if self.state in ("review", "cross", "edit"):
            self.state = "edit"
        else:
            self.state = "catalog"
        if self.replace_request(text):
            return
        if re.search(r"\b\d+ (?:pieces?|units?|bottles?|packs?) each\b", text):
            if (qty := amount(text)) is not None:
                self.pending = {"kind": "each", "qty": qty}
                self.prompt_pending()
                return
        segments = re.split(
            r"(?:,\s+|\s+and\s+)(?=(?:add |send |give |make )?"
            r"(?:\d+\s*(?:ml|litres?|l|g|kg)\b(?=\s*[,;]?\s*(?:x\s*)?\d+\b)"
            r"|(?:p\d{3}|parachute|saffola|livon|nihar|set wet)\b))", text,
        )
        if (len(segments) > 1 and find_skus(PACK.sub("", segments[0]), self.data.catalog)
                and not re.search(r"\b(?:between|either)\b", text)):
            family = None
            for segment in segments:
                skus = find_skus(segment, self.data.catalog, family)
                if len(skus) == 1:
                    family = [self.data.catalog[skus[0]]["name"].casefold()]
                self.queued.append({"text": segment, "family": family})
            self.next_item(now)
        else:
            self.order_phrase(text, now, fallback=self.last_ordered if self.last_ordered in self.cart else self.focus)

    def replace_request(self, text):
        match = re.search(r"\breplace (.+?) (?:with|by) (.+)", text)
        if not match:
            return False
        old_text, new_text = match.groups()
        old_sizes = size_keys(old_text)
        old_skus = find_skus(old_text, {sku: self.data.catalog[sku] for sku in self.cart})
        if not old_skus and old_sizes:
            old_skus = [sku for sku in self.cart if size_keys(self.data.catalog[sku]["pack"].lower()) & old_sizes]
        if len(old_skus) != 1:
            self.say("product")
            return True
        old = old_skus[0]
        family = self.data.catalog[old]["name"]
        options = find_skus(new_text, self.data.catalog)
        if not options and size_keys(new_text):
            options = find_skus(new_text, self.data.catalog, [family.casefold()])
        options = [sku for sku in options if sku != old]
        if len(options) == 1:
            self.propose_replacement(old, options[0], amount(new_text))
        elif options:
            self.pending = {"kind": "replace_pick", "old": old, "options": options, "qty": amount(new_text)}
            self.prompt_pending()
        else:
            self.say("unknown_replacement")
        return True

    def propose_replacement(self, old, sku, quantity, *, revalidating=False):
        self.state = "edit"
        self.focus = sku
        if quantity is None and not self.cart.get(old):
            self.pending = {"kind": "replace_qty", "old": old, "sku": sku, "revalidating": revalidating}
        else:
            quantity = self.cart[old] if quantity is None else quantity
            if quantity <= 0:
                self.say("invalid_quantity", product=self.data.label(sku))
                return
            self.pending = {"kind": "replace", "old": old, "sku": sku, "qty": quantity,
                            "revalidating": revalidating}
        self.prompt_pending()

    def remove_item(self, sku, now):
        if self.cart.pop(sku, None) is not None:
            self.state = "edit"
            self.say("removed", product=self.data.label(sku))
        else:
            self.say("not_in_draft", product=self.data.label(sku))
        self.next_item(now)

    def order_phrase(self, text, now, family=None, fallback=None):
        text = re.sub(r"^(?:actually|instead|no)[, ]+", "", text)
        skus = find_skus(text, self.data.catalog, family)
        names = find_skus(PACK.sub("", text), self.data.catalog, family)
        if not names and fallback:
            product_name = self.data.catalog[fallback]["name"]
            names = [sku for sku, product in self.data.catalog.items() if product["name"] == product_name]
        bulk = bulk_options(text, {sku: self.data.catalog[sku] for sku in names})
        if bulk and names:
            total, options = bulk
            if options:
                self.pending = {"kind": "bulk", "total": total, "options": options}
                self.prompt_pending()
            else:
                self.say("bulk_unavailable")
            return
        implicit = re.fullmatch(
            r"(?:(?:yes|okay)[, ]+)?(?:let's )?(?:please )?"
            r"(?:(?:send(?: me)?|give(?: me)?|make (?:it|that)|add(?: another)?|change it to|"
            r"(?:increase|reduce|decrease)(?: it)? (?:to|by)) )?"
            r"(?:-?\d+(?:\.\d+)?|some|a few|a couple)(?: (?:bottles?|pieces?|units?|boxes?|cartons?|cases?|"
            r"more|additional|extra|total|in|of|that|it|each|per|box|please|instead))*[.!]*", text
        )
        historical = re.search(r"\b(?:same as (?:the )?last time|same as (?:the |my )?previous order|"
                               r"double the previous order|more than last time)\b", text)
        if not skus and fallback and (
            implicit or historical or re.search(r"\b(?:more of that|that (?:size|product)|it to \d+|"
                                                r"from \d+ to \d+|remove it)\b", text)
        ) and (not size_keys(text) or size_keys(text) & size_keys(self.data.catalog[fallback]["pack"].lower())):
            skus = [fallback]
        if not skus:
            known = find_skus(PACK.sub("", text), self.data.catalog)
            if known:
                self.pending = {"kind": "pack", "options": known, "qty": amount(text)}
                self.prompt_pending()
            else:
                self.say("product")
            return
        if len(skus) > 1:
            self.pending = {"kind": "pack", "options": skus, "qty": amount(text)}
            self.prompt_pending()
            return
        sku = skus[0]
        self.focus = sku
        requested = amount(text)
        if sku in self.cart:
            self.state = "edit"
        if change := re.search(r"\bfrom \d+ (?:units )?to (\d+)\b", text):
            requested = int(change[1])
        if re.search(r"\b(?:do not|don't|won't|will not) (?:want|need|take|order|add|remove)\b", text):
            self.say("product")
            return
        if re.search(r"\bremove\b", text):
            self.remove_item(sku, now)
            return
        if requested == 0:
            self.pending = {"kind": "remove", "sku": sku}
            self.prompt_pending()
            return
        candidate = PACK.sub("", text)
        fraction = re.search(r"\b(\d+)\.\d+\b", candidate)
        if re.search(r"(?:^|[\s(])-\s*\d|\b(?:negative|minus)\b|\d+\s*/\s*\d+", candidate) or fraction:
            self.pending = {"kind": "quantity", "sku": sku}
            if fraction and not re.search(r"[-−]\s*\d|\b(?:negative|minus)\b", candidate):
                lower = int(fraction[1])
                self.say("fraction", product=self.data.label(sku), lower=lower, upper=lower + 1)
            else:
                self.say("invalid_quantity", product=self.data.label(sku))
            return
        if box := BOX.search(text):
            count = int(box[1])
            per_box = re.search(r"(\d+)\s*(?:bottles?|pieces?|units?)\s*(?:in|per)?\s*(?:each (?:box|carton)|"
                                r"per (?:box|carton)|a box|each)", text)
            base = self.cart.get(sku, 0) if re.search(r"\b(?:more|additional|extra|add)\b", text) else 0
            if per_box:
                self.set_quantity(sku, base + count * int(per_box[1]), now)
            else:
                self.pending = {"kind": "box", "sku": sku, "boxes": count, "base": base}
                self.prompt_pending()
            return
        previous = int(self.history.get(sku, {}).get("Last_Order_Quantity_Units", 0))
        current = self.cart.get(sku, 0)
        if historical and previous:
            quantity = previous * 2 if "double" in text else previous + (requested or 0) if "more than" in text else previous
            self.pending = {"kind": "quantity_confirm", "sku": sku, "qty": quantity}
        elif historical:
            self.pending = {"kind": "quantity", "sku": sku}
            self.say("no_quantity_estimate", product=self.data.label(sku))
            return
        elif requested is None and EXTRA.search(text):
            self.pending = {"kind": "additional", "sku": sku, "base": current}
        elif requested is not None and current and re.search(r"\bmake (?:it |that )?\d+ more\b", text):
            self.pending = {"kind": "ambiguous", "sku": sku, "base": current, "qty": requested}
        elif requested is None:
            stock = self.data.stock(self.retailer, sku)
            if stock is None or stock == 0:
                self.out_of_stock(sku, None, now, unknown=stock is None)
                return
            self.pending = {"kind": "quantity", "sku": sku}
        else:
            reducing = re.search(r"\b(?:reduce|decrease|cut)\b.*\bby\b", text)
            additive = re.search(r"\b(?:add|more|additional|extra|another|increase .*by)\b", text) and not re.search(
                r"\b(?:total|altogether)\b", text
            )
            quantity = current - requested if reducing else current + requested if additive else requested
            if quantity == 0:
                self.pending = {"kind": "remove", "sku": sku}
            else:
                self.set_quantity(sku, quantity, now)
                return
        self.prompt_pending()

    def offer_restock(self, sku, quantity, *, revalidating=False):
        kind = "restock_quantity" if quantity is None else "restock_permission"
        self.pending = {"kind": kind, "sku": sku, "qty": quantity, "revalidating": revalidating}
        self.prompt_pending()

    def restock(self, sku, quantity, now):
        self.data.record("restock_followup", self.retailer, now,
                         {"sku": sku, "quantity": quantity, "call_id": self.id,
                          "retailer_id": self.retailer, "distributor_id": self.profile["Distributor_ID"],
                          "contact_permission": True}, "pending")
        self.outcomes.add("pending_requirement")
        self.say("restock", product=self.data.label(sku))

    def out_of_stock(self, sku, quantity, now, *, unknown=False, revalidating=False):
        name = self.data.catalog[sku]["name"]
        options = [key for key, product in self.data.catalog.items()
                   if key != sku and product["name"] == name and self.can_suggest(key)]
        if options and not unknown:
            self.pending = {"kind": "alternative", "sku": sku, "options": options, "qty": quantity,
                            "revalidating": revalidating}
            self.prompt_pending()
        else:
            self.say("unknown_stock" if unknown else "unavailable", product=self.data.label(sku))
            self.offer_restock(sku, quantity, revalidating=revalidating)

    def set_quantity(self, sku, quantity, now, followup=0, *, revalidating=False, replace_old=None):
        product = self.data.catalog[sku]
        available = self.data.stock(self.retailer, sku)
        if replace_old and (available is None or quantity > available or quantity < product["minimum"]):
            self.say("replacement_changed", product=self.data.label(sku))
            if revalidating:
                self.offer_restock(replace_old, self.cart.get(replace_old), revalidating=True)
            else:
                self.next_item(now)
            return
        if type(quantity) is not int or quantity <= 0:
            self.pending = {"kind": "quantity", "sku": sku}
            self.say("invalid_quantity", product=self.data.label(sku))
        elif available is None or available < product["minimum"]:
            self.out_of_stock(sku, quantity, now, unknown=available is None, revalidating=revalidating)
        elif quantity < product["minimum"]:
            self.pending = {"kind": "minimum", "sku": sku, "qty": product["minimum"]}
            self.prompt_pending()
        elif quantity > available:
            self.pending = {"kind": "stock", "sku": sku, "qty": quantity, "available": available,
                            "revalidating": revalidating}
            self.prompt_pending()
        else:
            if replace_old:
                self.cart.pop(replace_old, None)
            if sku in self.cart or replace_old:
                self.state = "edit"
            self.cart[sku] = quantity
            self.focus = sku
            self.last_ordered = sku
            self.draft_status = "open"
            self.say("adjusted", product=self.data.label(sku), qty=quantity)
            if followup:
                self.offer_restock(sku, followup)
            else:
                self.next_item(now)
