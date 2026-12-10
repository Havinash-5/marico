import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from app import Simulator, clock
from marico.data import Data, IST


WORKBOOK = Path(__file__).resolve().parents[1] / "Marico_Synthetic_Data.xlsx"


class CallWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Path(self.directory.name) / "test.sqlite3"
        self.data = Data(WORKBOOK, self.db)
        self.app = Simulator(self.data)
        self.now = datetime(2026, 12, 10, 17, 30, tzinfo=IST)

    def start(self, rid="R002", verify=True, record=None):
        self.call = self.app.start(rid, self.now, record, simulated=True)
        if verify:
            self.say("Yes")
        return self.call

    def say(self, utterance="", **body):
        self.call = self.app.action(self.call["id"], {"revision": self.call["revision"],
                                    "at": self.now.isoformat(), "text": utterance, **body})
        return self.call["transcript"][-1]["text"]

    def cart(self):
        return {line["sku"]: line["quantity"] for line in self.call["cart"]}

    def records(self, kind):
        return [r for r in self.data.links(self.now)["records"] if r["kind"] == kind]

    def test_browser_clock_accepts_javascript_iso_dates(self):
        self.assertEqual(clock("2026-12-10T12:00:00.000Z"), self.now)

    def test_automatic_dial_uses_workbook_contact_and_calling_window(self):
        result = self.app.dial(self.now.replace(hour=22), "R002")
        self.assertEqual(result["contact"], self.data.retailers["R002"]["Synthetic_Contact_ID"])
        self.assertEqual(result["call"]["state"], "identity")
        self.assertEqual(result["call"]["transcript"][0]["role"], "agent")
        self.assertTrue(result["demo_at"])
        with self.assertRaisesRegex(ValueError, "Do Not Call"):
            self.app.dial(self.now, "R001")

    def test_automatic_dial_prioritises_due_callbacks(self):
        self.start()
        self.say("Call me in ten minutes")
        self.now += timedelta(minutes=10)
        result = self.app.dial(self.now)
        self.assertEqual(result["call"]["retailer"], "R002")
        self.assertEqual(self.app.calls[result["call"]["id"]].source, "callback")

    def test_voice_transcript_comma_before_pack_still_selects_exact_sku(self):
        self.start()
        self.say("Please send me five bottles of Parachute coconut oil, 500ml.")
        self.assertEqual(self.cart(), {"P001": 5})

    def test_voice_transcript_conjunction_before_only_sku_is_one_request(self):
        self.start()
        self.say("Please send me five models and parachute coca-toil, five hundred milliliters.")
        self.assertEqual(self.cart(), {"P001": 5})

    def test_all_call_messages_are_english_from_the_greeting(self):
        self.assertEqual(self.data.preferences["R062"]["Preferred_Language"], "Hindi")
        self.start("R062", verify=False)
        self.assertEqual(self.call["language"], "en")
        self.assertIn("Hello. Am I speaking with Ganesh Provision Store?", self.call["transcript"][0]["text"])
        self.say("Yes")
        self.assertIn("calling from Marico", self.call["transcript"][-1]["text"])
        self.say("Yes, I'm available to place the order")
        self.assertEqual(self.call["state"], "requirements")
        self.assertIn("running low", self.call["transcript"][-1]["text"])
        self.assertTrue(all(message["language"] == "en" for message in self.call["transcript"]))

    def test_language_preference_does_not_affect_automatic_dial_priority(self):
        alternative = next(
            rid for rid, row in self.data.preferences.items()
            if row["Preferred_Language"] not in ("English", "Hindi")
            and not self.data.eligibility(rid, self.now)
        )
        with patch.object(self.data, "calling_priority", side_effect=lambda rid, now: {
            "score": 10 if rid == alternative else 0
        }):
            selected = self.app.dial(self.now)
        self.assertEqual(selected["call"]["retailer"], alternative)
        self.assertEqual(selected["call"]["language"], "en")

    def test_natural_availability_and_order_ready_phrases(self):
        for reply in ("Yes, you can take my order", "Let's place the order", "I'm free to talk now"):
            with self.subTest(reply=reply):
                self.start("R062", verify=False)
                self.say("Yes")
                self.say(reply)
                self.assertEqual(self.call["state"], "requirements")
                self.say("Goodbye")

    def test_availability_callback_requests_without_me(self):
        for reply in (
            "Could you call after five minutes?",
            "No, I'm not available right now. Could you please call after five minutes?",
        ):
            with self.subTest(reply=reply):
                self.start("R062", verify=False)
                self.say("Yes")
                self.say(reply)
                self.assertEqual(self.call["state"], "ended")
                self.assertEqual(self.call["language"], "en")
                record = self.records("callback")[0]
                self.assertEqual(record["details"]["due"], (self.now + timedelta(minutes=5)).isoformat())

    def test_declined_timed_callback_does_not_schedule_one(self):
        self.start("R062", verify=False)
        self.say("Yes")
        self.say("Please don't call after five minutes.")
        self.assertFalse(self.records("callback"))
        self.assertFalse(self.data.eligibility("R062", self.now))

    def test_availability_clarification_does_not_replay_introduction(self):
        self.start("R062", verify=False)
        intro = self.say("Yes")
        clarification = self.say("I did not catch the question")
        self.assertNotEqual(clarification, intro)
        self.assertEqual(self.call["language"], "en")
        self.assertIn("prefer a callback", clarification)
        self.say("Yes, I am free to talk.")
        self.assertEqual(self.call["state"], "requirements")

    def test_ganesh_identity_accepts_natural_spoken_affirmation(self):
        self.start("R062", verify=False)
        self.say("Yes, it is a Ganesh Provision store.")
        self.assertEqual(self.call["state"], "availability")

    def test_identity_retry_ends_without_marking_wrong_number(self):
        self.start("R062", verify=False)
        for _ in range(4):
            self.say("unintelligible", unclear=True)
        self.assertEqual(self.call["state"], "ended")
        self.assertIn("identity_unverified", self.call["outcomes"])
        self.assertFalse(self.data.eligibility("R062", self.now))

    def test_voice_identity_checks_an_affirmative_with_a_misheard_name(self):
        self.start("R062", verify=False)
        unprompted = {"text": "Yes, it is again a revision store.", "language": "en", "logprob": -0.62}
        guided = {"text": "Yes, it is a Ganesh Provision Store", "language": "en", "logprob": -0.35}
        with patch.object(self.app.speech, "transcribe", side_effect=[unprompted, guided]) as speech:
            confirmed = self.app.voice_turn(self.call["id"], b"audio", self.call["revision"],
                                            self.now.isoformat())
            self.assertEqual(confirmed["state"], "availability")
            speech.assert_called_with(b"audio", hotwords="Ganesh Provision Store")

    def test_representative_can_reply_by_voice(self):
        self.start()
        self.app.set_desk(True)
        self.say("Please connect me with a sales representative.")
        self.say(action="join")
        with patch.object(self.app.speech, "transcribe", return_value={"text": "How can I help?", "language": "en"}):
            transferred = self.app.voice_turn(self.call["id"], b"audio", self.call["revision"],
                                              self.now.isoformat(), role="representative")
            self.assertEqual(transferred["transcript"][-1]["role"], "representative")
            self.assertEqual(transferred["transcript"][-1]["text"], "How can I help?")

    def test_voice_turn_processes_english_and_ignores_stale_audio(self):
        self.start(verify=False)
        revision = self.call["revision"]
        with patch.object(self.app.speech, "transcribe", return_value={"text": "Yes"}) as speech:
            verified = self.app.voice_turn(self.call["id"], b"audio", revision, self.now.isoformat())
            self.assertEqual(verified["state"], "availability")
            self.assertEqual(verified["transcript"][-2]["text"], "Yes")
            self.assertEqual(verified["language"], "en")
            self.app.voice_turn(self.call["id"], b"audio", revision, self.now.isoformat())
            speech.assert_called_once_with(b"audio")

    def test_unclear_voice_does_not_submit_order(self):
        self.start()
        self.say("Send me P001 4 units")
        self.say("Nothing else")
        with patch.object(self.app.speech, "transcribe", return_value={"text": "Yes", "unclear": True}) as speech:
            still_draft = self.app.voice_turn(self.call["id"], b"audio", self.call["revision"],
                                             self.now.isoformat())
            self.assertEqual(still_draft["state"], "review")
            self.assertIsNone(still_draft["order"])
            speech.assert_called_once_with(b"audio")

    def test_priority_and_dnc(self):
        self.data.history["R002"] = {"P002": {**self.data.history["R002"]["P002"], "Order_Date": "2026-11-22"}}
        self.data.preferences["R002"]["Purchase_Frequency_Days"] = "15"
        score = self.data.calling_priority("R002", self.now)
        self.assertEqual(score, {"days_since_purchase": 18, "frequency_days": 15, "score": 1.2})
        self.start()
        self.say("Call me in ten minutes")
        callback = self.records("callback")[0]
        self.assertEqual(callback["details"]["due"], (self.now + timedelta(minutes=10)).isoformat())
        self.now += timedelta(minutes=10)
        self.assertEqual(self.app.overview(self.now)["priority"]["record"], callback["id"])
        self.start(record=callback["id"])
        self.say("No thanks")
        self.assertFalse(self.data.eligibility("R002", self.now))
        self.start(verify=False)
        self.say("No thanks")
        self.assertFalse(self.data.eligibility("R002", self.now))
        self.start()
        self.say("Call me in one hour")
        self.start()
        self.assertIn("respect your preference", self.say("Please don't call me again"))
        self.assertEqual(self.records("callback")[0]["status"], "cancelled")
        self.assertEqual(self.records("preference_update")[0]["details"]["value"], "Yes")
        with self.assertRaisesRegex(ValueError, "Do Not Call"):
            self.start()
        self.app.overview(self.now)

    def test_stock_first_historical_suggestions_and_quantity(self):
        self.start()
        self.assertIn("running low", self.say("Yes, I am available"))
        for sku in self.data.catalog:
            self.data.restock("D001", sku, 0 if sku == "P008" else 100)
        result = self.say("Please suggest products")
        self.assertNotIn("Saffola Active", result)
        sku = self.app.calls[self.call["id"]].pending["sku"]
        current = self.data.label(sku)
        self.say(f"I have 1 unit of {current} in stock")
        self.assertEqual(self.app.calls[self.call["id"]].retail_stock[sku], 1)
        result = self.say("How many bottles should I order?")
        self.assertIn("average monthly purchase", result)
        self.assertEqual(self.cart(), {})
        quantity = self.app.calls[self.call["id"]].pending["qty"]
        self.say("Yes")
        self.assertEqual(self.cart(), {sku: quantity})
        self.say("Skip")
        result = self.say("Skip")
        self.assertIn("more suggestions", result)
        self.say("Yes")
        result = self.say("Please send me P001 6")
        self.assertIn("anything else", result)
        self.assertEqual(self.cart().get("P001"), 6)

    def test_cross_sell_upsell_and_replenishment(self):
        for label, rid in [
            ("Parachute 200 ml to 500 ml trade-up", "R002"),
            ("Saffola Oats cross-sell", "R003"),
            ("Saffola Gold replenishment", "R004"),
        ]:
            self.data.preferences[rid]["Cross_Sell_Opportunity"] = label
            start, _ = self.data.preferences[rid]["Preferred_Calling_Window"].split("-")
            hour = int(start[:2])
            self.now = self.now.replace(hour=hour)
            if label == "Saffola Gold replenishment":
                self.data.history[rid]["P006"] = self.data.history["R001"]["P007"]
            self.start(rid)
            self.say("Send me P002 5")
            result = self.say("Nothing else")
            expect = "500 ml" if "trade-up" in label else "Saffola Oats" if "Oats" in label else "Saffola Gold"
            self.assertIn(expect, result)
            self.assertEqual(self.cart(), {"P002": 5})
            self.assertIn("Grand total 420", self.say("No thanks"))
            self.say("Goodbye")

    def test_quantities_edits_and_full_final_confirmation(self):
        self.start()
        self.say("Send me a dozen bottles of Parachute Coconut Oil 200 ml")
        self.assertEqual(self.cart(), {"P002": 12})
        self.say("Send me the same as last time")
        previous = int(self.data.history["R002"]["P002"]["Last_Order_Quantity_Units"])
        self.assertIn("Shall I set", self.call["transcript"][-1]["text"])
        self.assertEqual(self.cart()["P002"], 12)
        self.say("Yes")
        self.assertEqual(self.cart()["P002"], previous)
        self.assertIn("1 litre", self.say("Send me 10 litres of Saffola Gold"))
        self.assertIn("5 litre", self.call["transcript"][-1]["text"])
        self.say("5 litre")
        self.assertEqual(self.cart().get("P007"), 2)
        self.say("Send me P002 10")
        result = self.say("Reduce P002 by five units")
        self.assertEqual(self.cart().get("P002"), 5)
        self.assertIn("Grand total 2060", result)
        self.assertIn("Saffola Gold 5 litre", result)
        self.assertIn("replace", self.say("Replace 200 ml with 500 ml"))
        self.assertIn("P002", self.cart())
        self.say("Yes")
        self.assertEqual(self.cart(), {"P001": 5, "P007": 2})
        self.say("Send me P001 2.5 bottles")
        self.assertEqual(self.cart()["P001"], 5)
        self.say("Make it zero")
        self.assertIn("Do you want me to remove", self.call["transcript"][-1]["text"])
        self.assertIn("P001", self.cart())
        self.say("Yes")
        self.assertNotIn("P001", self.cart())
        self.say("Remove P007")
        self.assertFalse(self.cart())
        self.say("Send me P001 3")
        self.say("Cancel the entire order")
        self.assertFalse(self.cart())
        self.assertFalse(self.data.links(self.now)["orders"])

    def test_partial_stock_requires_separate_permission_and_fresh_order(self):
        self.data.restock("D001", "P001", 10)
        self.start()
        self.assertIn("10 units", self.say("Send me P001 15 units"))
        self.assertFalse(self.cart())
        self.assertFalse(self.records("restock_followup"))
        self.assertIn("contact you", self.say("Yes"))
        self.assertEqual(self.cart(), {"P001": 10})
        self.assertFalse(self.records("restock_followup"))
        self.say("Yes, please call me when it comes back")
        self.assertEqual(self.records("restock_followup")[0]["details"]["quantity"], 5)
        self.say("Nothing else")
        self.say("Okay")
        self.assertIsNone(self.call["order"])
        self.say("Yes, proceed")
        self.assertEqual(self.call["order"]["total_paise"], 176000)
        self.data.restock("D001", "P001", 25)
        record = self.records("restock_followup")[0]
        self.start(record=record["id"])
        self.assertIn("5 units", self.say("Yes"))
        self.assertFalse(self.cart())
        self.say("Yes")
        self.assertEqual(self.cart(), {"P001": 5})
        self.assertIsNone(self.call["order"])
        self.say("Nothing else")
        self.say("Confirm the order")
        self.assertEqual(self.call["order"]["total_paise"], 88000)

    def test_zero_stock_decline_and_moq(self):
        self.data.restock("D001", "P012", 0)
        self.data.restock("D001", "P013", 0)
        self.assertGreater(self.data.stock("R011", "P012") or 0, 0)
        self.data.catalog["P001"]["minimum"] = 5
        self.start()
        self.assertIn("currently unavailable", self.say("Send me P012 7 units"))
        self.say("No thanks")
        self.assertFalse(self.records("restock_followup"))
        self.assertIn("minimum", self.say("Send me P001 3 units"))
        self.assertFalse(self.cart())
        self.say("Yes")
        self.assertEqual(self.cart(), {"P001": 5})
        self.say("Send me P001 minus 5 units")
        self.assertEqual(self.cart(), {"P001": 5})

    def test_disconnect_and_silence_persist_draft(self):
        self.start()
        self.say("Send me P001 4 units")
        self.say("Nothing else")
        self.assertIn("able to hear me", self.say(silence=True))
        self.assertIn("connection issue", self.say(silence=True))
        self.assertIsNone(self.call["order"])
        log = self.data.links(self.now)["call_logs"][0]
        self.assertIn("disconnected", log["outcomes"])
        self.assertEqual(log["saved_draft"][0]["quantity"], 4)
        self.start()
        self.say("Send me P002 2 units")
        call_id = self.call["id"]
        app_after_restart = Simulator(self.data)
        saved = app_after_restart.call_state(call_id)
        self.assertEqual(saved["state"], "ended")
        self.assertIsNone(saved["order"])
        self.assertEqual(saved["cart"][0]["quantity"], 2)

    def test_complaint_sales_desk_and_market_record(self):
        self.start()
        self.assertIn("product was affected", self.say("Last time I ordered 20 bottles, but I received only 15."))
        text = self.say("Parachute Coconut Oil 500 ml")
        self.assertIn("continue", text.lower())
        complaint = self.records("distribution_complaint")[0]["details"]
        self.assertEqual((complaint["category"], complaint["ordered_quantity"], complaint["received_quantity"]),
                         ("incorrect_quantity", 20, 15))
        self.assertEqual(complaint["affected_skus"], ["P001"])
        self.say("Yes")
        self.assertIn("which product you ordered", self.say("I received Nihar coconut oil instead of Parachute coconut oil"))
        self.say("I ordered P001 but received P018")
        self.assertEqual(self.records("distribution_complaint")[0]["details"]["category"], "wrong_product")
        self.assertIn("unavailable", self.say("I want to speak to a sales representative"))
        self.assertEqual(self.records("human_escalation")[0]["details"]["retailer"]["Retailer_ID"], "R002")
        self.assertFalse(self.records("callback"))
        self.say("Yes")
        self.say("After one hour")
        self.assertEqual(self.records("callback")[0]["details"]["reason"], "sales_escalation")
        self.start()
        self.app.set_desk(True)
        self.assertIn("please hold", self.say("Connect me to a sales representative").lower())
        self.say(action="join")
        self.say("Hello", action="representative")
        self.assertEqual(self.call["transcript"][-1]["role"], "representative")
        self.say(action="end")
        self.start()
        self.say("I already bought from another company, brand Acme, because they offered 15% discount")
        self.say("I decline to answer")
        market = self.records("competitor_insight")[0]["details"]
        self.assertEqual(market["competitor_brand"], "acme")
        self.assertEqual(market["discount"], "15%")
        self.assertIsNone(market["quantity"])
        self.say("Goodbye")

    def test_atomic_checkout_requotes_and_is_idempotent(self):
        self.data.restock("D001", "P001", 10)
        self.start()
        self.say("Send me P001 7")
        self.say("Nothing else")
        self.assertIsNone(self.call["order"])
        previous = self.data.checkout("other-call", "R003", {"P001": 8}, self.now)[0]
        self.assertIn("2 units", self.say("Yes"))
        self.assertIsNone(self.call["order"])
        self.assertIn("contact you", self.say("Yes"))
        self.say("No")
        self.assertIn("Grand total 352", self.call["transcript"][-1]["text"])
        self.data.catalog["P001"]["price_paise"] = 18000
        self.assertIn("price changed", self.say("Yes"))
        self.assertIsNone(self.call["order"])
        self.say("Yes")
        self.assertEqual(self.call["order"]["total_paise"], 36000)
        self.assertEqual(self.data.checkout("other-call", "R003", {"P001": 8}, self.now)[0], previous)
        self.data.restock("D001", "P001", 8)
        with ThreadPoolExecutor(2) as pool:
            orders = list(pool.map(lambda call: self.data.checkout(call, "R003", {"P001": 8}, self.now), ["a", "b"]))
        self.assertEqual(sum(bool(order) for order, _ in orders), 1)
        self.assertEqual(self.data.stock("R002", "P001"), 0)

    def test_enquiry_and_language_request_preserve_english_order_context(self):
        self.start()
        self.assertIn("running low", self.say("Yes, I am available"))
        self.assertIn("₹176", self.say("What is the price of Parachute 500 ml?"))
        self.assertEqual(self.cart(), {})
        self.assertIn("₹220", self.say("What is the MRP for P001?"))
        self.assertIn("verified", self.say("What are the ingredients of P001?"))
        self.say("Send me P001 5 units")
        self.say("Can we speak in Telugu instead?", language="te")
        self.assertEqual(self.call["language"], "en")
        self.assertEqual(self.call["transcript"][-1]["language"], "en")
        self.assertEqual(self.cart(), {"P001": 5})
        self.say("Actually make that 7")
        self.assertEqual(self.cart(), {"P001": 7})
        self.assertIn("Grand total 1232", self.call["transcript"][-1]["text"])
        self.say("Call back tomorrow at 5 pm")
        self.assertTrue(self.records("callback"))


if __name__ == "__main__":
    unittest.main()
