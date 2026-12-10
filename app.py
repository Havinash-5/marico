#!/usr/bin/env python3
"""Run the Marico voice simulator, prepare the local speech model, or update inventory."""
import argparse
import json
import logging
import re
import threading
from time import monotonic
from datetime import datetime, time, timedelta
from difflib import SequenceMatcher
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from marico.call import Call
from marico.data import Data, IST
from marico.interpret import confirms_retailer
from marico.language import CALL_LANGUAGE
from marico.speech import AUDIO_TYPES, MAX_AUDIO_BYTES, SETUP_MESSAGE, LocalSpeaker, OfflineSpeech

ROOT = Path(__file__).resolve().parent
SPEECH_MODELS = ROOT / "var" / "voice"
SPEECH_MODEL = SPEECH_MODELS / "whisper-small"


def clock(value=None):
    if not value:
        return datetime.now(IST)
    if not isinstance(value, str):
        raise ValueError("Enter a valid simulation date and time.")
    result = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    return result.astimezone(IST) if result.tzinfo else result.replace(tzinfo=IST)


class Simulator:
    def __init__(self, data):
        self.data = data
        self.speech = OfflineSpeech(SPEECH_MODEL, "small", backup=SPEECH_MODELS / "whisper-base")
        self.speaker = LocalSpeaker()
        self.data.recover_interrupted()
        self.calls = {}
        self.lock = threading.Lock()
        self.desk_lock = threading.Lock()
        self.desk_until = 0
        self.desk_call = None

    def set_desk(self, available):
        with self.desk_lock:
            self.desk_until = monotonic() + 12 if available else 0

    def reserve_representative(self, call_id):
        with self.desk_lock:
            if self.desk_until <= monotonic() or self.desk_call is not None:
                return False
            self.desk_call = call_id
            return True

    def release_desk(self, call):
        if call.transfer:
            self.data.claim_record(call.transfer, "ended", "waiting")
            self.data.claim_record(call.transfer, "ended", "connected")
        with self.desk_lock:
            if self.desk_call == call.id:
                self.desk_call = None

    def overview(self, now):
        links = self.data.links(now)
        due_callbacks = sorted(
            (record for record in links["records"] if record["kind"] == "callback" and record.get("can_start")
             and not self.retailer_active(record["retailer"])),
            key=lambda record: record["details"]["due"],
        )
        callback_retailers = {record["retailer"] for record in due_callbacks}
        retailers = []
        for rid, retailer in self.data.retailers.items():
            pref = self.data.preferences[rid]
            retailers.append({
                "id": rid, "name": retailer["Retailer_Name"], "city": retailer["City"],
                "contact": retailer["Synthetic_Contact_ID"],
                "language": "English", "window": pref["Preferred_Calling_Window"],
                "blocked": self.data.eligibility(rid, now),
                "scheduled_callback": rid in callback_retailers,
                "already_active": self.retailer_active(rid), **self.data.calling_priority(rid, now),
            })
        retailers.sort(key=lambda row: (not row["scheduled_callback"], bool(row["blocked"]), -row["score"], row["id"]))
        ready = next((record for record in reversed(links["records"]) if record["kind"] == "restock_followup"
                      and record.get("can_start") and not self.retailer_active(record["retailer"])), None)
        ordinary = next((row for row in retailers if not row["blocked"] and not row["already_active"]), None)
        first = due_callbacks[0] if due_callbacks else ready
        priority = ({"retailer": first["retailer"], "record": first["id"], "kind": first["kind"]}
                    if first else {"retailer": ordinary["id"], "kind": "replenishment"} if ordinary else None)
        return {"now": now.isoformat(), "retailers": retailers, "priority": priority,
                "callback_queue": due_callbacks, **links,
                "local_voice": self.speech.available}

    def dial(self, now, retailer_id=None, simulated=False):
        """Start the next simulated outbound call without a retailer-side dial action."""
        if retailer_id is not None and not isinstance(retailer_id, str):
            raise ValueError("Choose a valid retailer.")
        if retailer_id is not None and retailer_id not in self.data.retailers:
            raise ValueError("Choose a valid retailer.")

        def select(at):
            view = self.overview(at)
            if retailer_id is not None:
                entry = next(row for row in view["retailers"] if row["id"] == retailer_id)
                if entry["already_active"]:
                    raise ValueError("A call to this retailer is already open.")
                callbacks = [row for row in view["callback_queue"] if row["retailer"] == retailer_id]
                pending = [row for row in view["records"] if row["kind"] == "restock_followup"
                           and row["retailer"] == retailer_id and row.get("can_start")]
                if callbacks or pending:
                    return retailer_id, (callbacks or pending)[0]["id"]
                if not entry["blocked"]:
                    return retailer_id, None
                if not entry["blocked"].startswith("Outside"):
                    raise ValueError(entry["blocked"])
                return None
            priority = view["priority"]
            return (priority["retailer"], priority.get("record")) if priority else None

        selected = select(now)
        demo_at = now if simulated else None
        if not selected:
            opening = self.data.preferences[retailer_id]["Preferred_Calling_Window"].split("-")[0] if retailer_id else "17:30"
            demo_at = datetime.combine(now.date(), time.fromisoformat(opening), IST)
            if demo_at <= now:
                demo_at += timedelta(days=1)
            selected = select(demo_at)
        if not selected:
            raise ValueError("There are no eligible retailers for an automatic call.")
        retailer, record_id = selected
        profile = self.data.retailers[retailer]
        return {
            "call": self.start(retailer, demo_at or now, record_id, simulated=demo_at is not None),
            "retailer_name": profile["Retailer_Name"], "contact": profile["Synthetic_Contact_ID"],
            "demo_at": demo_at.isoformat() if demo_at else None, "local_speaker": self.speaker.available,
        }

    def retailer_active(self, retailer):
        return any(call.retailer == retailer and call.state != "ended" for call in self.calls.copy().values())

    def start(self, retailer, now, record_id=None, simulated=False):
        with self.lock:
            if retailer not in self.data.retailers:
                raise ValueError("Choose a valid retailer.")
            record = self.data.get_record(record_id) if record_id is not None else None
            callback = None
            if record_id is not None:
                if not record or record["retailer"] != retailer:
                    raise ValueError("Choose a follow-up belonging to this retailer.")
                if record["kind"] == "callback":
                    callback = record
                elif (record["kind"] != "restock_followup" or record["status"] != "ready"
                      or record["details"].get("contact_permission") is not True
                      or not self.data.stock(retailer, record["details"]["sku"])):
                    raise ValueError("This replenishment follow-up is not ready.")
            blocked = self.data.eligibility(retailer, now, callback)
            if blocked:
                raise ValueError(blocked)
            if self.retailer_active(retailer):
                raise ValueError("A call to this retailer is already open.")
            source = record["kind"] if record else "replenishment"
            call = Call(self.data, retailer, now, record if record and not callback else None,
                        self.reserve_representative, source)
            call.simulated = simulated
            if record and not self.data.claim_record(record_id, "called", record["status"]):
                raise ValueError("This follow-up was already taken.")
            try:
                call.persist()
            except Exception:
                if record:
                    self.data.claim_record(record_id, record["status"], "called")
                raise
            self.calls[call.id] = call
            return call.snapshot()

    def call_state(self, call_id):
        call = self.calls.get(call_id)
        if call is None:
            return self.data.saved_call(call_id)
        with call.lock:
            with self.desk_lock:
                desk_offline = self.desk_until <= monotonic()
            if desk_offline and call.state == "transferred" and self.data.claim_record(
                call.transfer, "unavailable", "waiting"
            ):
                self.release_desk(call)
                call.state = "escalation_callback"
                call.callback_reason = "sales_escalation"
                call.frames = []
                call.say("rep_unavailable")
                call.append_reply()
                call.persist()
            return call.snapshot()

    def voice_turn(self, call_id, audio, revision, at=None, role="retailer"):
        if role not in ("retailer", "representative"):
            raise ValueError("Unknown call participant.")
        snapshot = self.call_state(call_id)
        if snapshot is None:
            raise ValueError("This call is no longer available.")
        if snapshot["state"] == "ended" or revision != snapshot["revision"]:
            return snapshot
        if role == "representative" and snapshot["state"] != "transferred":
            raise ValueError("Join the transfer before speaking.")
        result = self.speech.transcribe(audio)
        if snapshot["state"] == "identity" and role == "retailer":
            result = self.clarify_spoken_name(audio, snapshot["retailer"], result)
        if role == "representative":
            current = self.call_state(call_id)
            if current["state"] == "ended" or not result.get("text") or result.get("unclear"):
                return current
            return self.action(call_id, {"action": "representative", "text": result["text"], "at": at})
        return self.action(call_id, {**result, "revision": revision, "at": at})

    def clarify_spoken_name(self, audio, retailer, result):
        name = self.data.retailers[retailer]["Retailer_Name"]
        text = result.get("text", "").casefold()
        if result.get("unclear") or confirms_retailer(text, name):
            return result
        # Keep the initial, unprompted affirmation. Use the outlet name only to
        # resolve a close-sounding shop name with a more confident second decode.
        match = re.fullmatch(r"(?:yes|yeah|yep)[,. ]+(?:this is|it is)[,. ]+(.+?)[.!]*", text)
        if not match or re.search(r"\b(?:no|not|wrong|isn't|don't)\b", text):
            return result
        heard = re.sub(r"^(?:a|the) ", "", match[1])
        other_names = {row["Retailer_Name"].casefold() for rid, row in self.data.retailers.items() if rid != retailer}
        if heard in other_names:
            return result
        if SequenceMatcher(None, heard, name.casefold()).ratio() < 0.72:
            return result
        guided = self.speech.transcribe(audio, hotwords=name)
        if (not guided.get("unclear") and guided.get("logprob", -1) >= result.get("logprob", 0) + 0.15
                and confirms_retailer(guided.get("text", "").casefold(), name)):
            return guided
        return result

    def action(self, call_id, body):
        call = self.calls.get(call_id)
        if call is None:
            saved = self.data.saved_call(call_id)
            if saved:
                return saved
            raise ValueError("This call is no longer available.")
        with call.lock:
            action = body.get("action", "turn")
            if call.state == "ended":
                return call.snapshot()
            event_time = max(call.now, clock(body.get("at")) if body.get("at") or not call.simulated else call.now)
            if action == "join":
                if call.state != "transferred" or not self.data.claim_record(call.transfer, "connected", "waiting"):
                    raise ValueError("This transfer is no longer waiting.")
                call.now = event_time
                call.message("system", "A sales representative joined the call.")
            elif action in ("end", "disconnect"):
                if action == "disconnect":
                    call.disconnect(event_time)
                else:
                    call.now = event_time
                    call.close()
                    call.message("system", "The simulated call ended.")
            elif action in ("turn", "representative"):
                text = body.get("text", "")
                if not isinstance(text, str) or len(text) > 2000:
                    raise ValueError("Use a message of up to 2,000 characters.")
                if action == "representative":
                    if call.state != "transferred" or not any(
                        msg["role"] == "system" and "joined" in msg["text"] for msg in call.transcript
                    ):
                        raise ValueError("Join the transfer before speaking.")
                    if text.strip():
                        call.now = event_time
                        call.message("representative", text.strip())
                else:
                    if body.get("revision") != call.revision:
                        return call.snapshot()
                    try:
                        call.turn(text, event_time, unclear=body.get("unclear") is True,
                                  silence=body.get("silence") is True)
                    except Exception:
                        if call.state != "transferred":
                            self.release_desk(call)
                        raise
            else:
                raise ValueError("Unknown call action.")
            if call.state == "ended":
                self.release_desk(call)
            call.persist()
            return call.snapshot()


def handler(simulator):
    class Handler(BaseHTTPRequestHandler):
        def write(self, body, mime, status=200):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def json(self, value, status=200):
            self.write(json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8", status)

        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            home = "index.html" if "desk" in query else "live-call.html"
            files = {"/": (home, "text/html"), "/app.js": ("app.js", "text/javascript"),
                     "/live-call.js": ("live-call.js", "text/javascript"),
                     "/voice-capture.js": ("voice-capture.js", "text/javascript"),
                     "/style.css": ("style.css", "text/css")}
            parts = url.path.strip("/").split("/")
            try:
                if url.path in files:
                    file, mime = files[url.path]
                    self.write((ROOT / "static" / file).read_bytes(), mime + "; charset=utf-8")
                elif url.path == "/api/overview":
                    self.json(simulator.overview(clock(parse_qs(url.query).get("at", [None])[0])))
                elif len(parts) == 5 and parts[:2] == ["api", "calls"] and parts[3] == "speech":
                    self.call_audio(parts[2], int(parts[4]))
                elif url.path.startswith("/api/calls/"):
                    snapshot = simulator.call_state(url.path.rsplit("/", 1)[-1])
                    if snapshot is None:
                        self.json({"error": "Call not found."}, 404)
                    else:
                        self.json(snapshot)
                else:
                    self.json({"error": "Page not found."}, 404)
            except ValueError as exc:
                self.json({"error": str(exc)}, 400)

        def call_audio(self, call_id, index):
            snapshot = simulator.call_state(call_id)
            transcript = snapshot["transcript"] if snapshot else []
            message = transcript[index] if 0 <= index < len(transcript) else None
            if not message or message["role"] not in ("agent", "representative", "retailer"):
                self.json({"error": "Spoken message not found."}, 404)
                return
            if message["language"] != CALL_LANGUAGE:
                self.json({"error": "Spoken playback is available in English."}, 404)
                return
            audio = simulator.speaker.speak(message["text"])
            if audio is None:
                self.json({"error": "No local English voice is available."}, 503)
                return
            self.write(audio, "audio/wav")

        def voice_turn(self, url, call_id):
            if not simulator.speech.available:
                self.json({"error": SETUP_MESSAGE}, 503)
                return
            mime = self.headers.get_content_type()
            if mime not in AUDIO_TYPES:
                self.json({"error": "The voice reply must be sent as audio."}, 415)
                return
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_AUDIO_BYTES:
                self.json({"error": "Record a shorter reply and try again."}, 413)
                return
            query = parse_qs(url.query)
            revision = int(query.get("revision", ["-1"])[0])
            at = query.get("at", [None])[0]
            role = query.get("role", ["retailer"])[0]
            audio = self.rfile.read(length)
            self.json(simulator.voice_turn(call_id, audio, revision, at, role))

        def do_POST(self):
            try:
                url = urlsplit(self.path)
                parts = url.path.strip("/").split("/")
                if len(parts) == 4 and parts[:2] == ["api", "calls"] and parts[3] == "audio":
                    self.voice_turn(url, parts[2])
                    return
                if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    raise ValueError("Send a JSON request.")
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192:
                    raise ValueError("Invalid request size.")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("Expected a JSON object.")
                if self.path == "/api/calls":
                    self.json(simulator.start(body.get("retailer"), clock(body.get("at")), body.get("record"),
                                              simulated=bool(body.get("at"))), 201)
                elif self.path == "/api/dial":
                    if simulator.speech.available:
                        self.json(simulator.dial(clock(body.get("at")), body.get("retailer"),
                                                 simulated=bool(body.get("at"))), 201)
                    else:
                        self.json({"error": SETUP_MESSAGE}, 503)
                elif self.path == "/api/desk":
                    simulator.set_desk(body.get("available") is True)
                    self.json({"available": body.get("available") is True})
                elif self.path.startswith("/api/calls/"):
                    self.json(simulator.action(self.path.rsplit("/", 1)[-1], body))
                else:
                    self.json({"error": "Endpoint not found."}, 404)
            except (ValueError, TypeError) as exc:
                self.json({"error": str(exc)}, 400)
            except Exception:
                logging.exception("Call request failed")
                self.json({"error": "The request could not be completed."}, 500)

        def log_message(self, *_args):
            pass

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, default=ROOT / "Marico_Synthetic_Data.xlsx")
    parser.add_argument("--db", type=Path, default=ROOT / "var" / "marico.sqlite3")
    parser.add_argument("--port", type=int, default=8000)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("prepare-voice", help="Download and verify the local Whisper speech model")
    restock = commands.add_parser("restock", help="Set the current inventory snapshot for a SKU")
    restock.add_argument("distributor")
    restock.add_argument("sku")
    restock.add_argument("quantity", type=int)
    args = parser.parse_args()
    if args.command == "prepare-voice":
        if not OfflineSpeech(SPEECH_MODEL, "small").available:
            print("Preparing the local microphone model. The first setup downloads the weights.", flush=True)
        try:
            OfflineSpeech(SPEECH_MODEL, "small").prepare()
        except ImportError:
            parser.error("Install requirements-voice.txt in this Python environment first.")
        except Exception as exc:
            parser.exit(1, f"Voice setup did not finish: {exc}\n")
        print(f"Local voice model ready in {SPEECH_MODEL}")
        return
    data = Data(args.workbook, args.db)
    if args.command == "restock":
        try:
            data.restock(args.distributor, args.sku, args.quantity)
        except ValueError as exc:
            parser.error(str(exc))
        print(f"Updated {args.distributor}/{args.sku} to {args.quantity} units.")
        return
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler(Simulator(data))) as server:
        print(f"Voice simulator available at http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
