"use strict";

const byId = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);
const transfer = params.get("transfer");
const demo = params.get("at");
const target = byId("live-target");
const currency = new Intl.NumberFormat("en-IN", {style: "currency", currency: "INR"});
let directory = [];
let call;
let phase;
let context;
let stream;
let mic;
let frames;
let output;
let playback;
let speechRun = 0;
let playbackStarted = 0;
let silenceTimer;
let transferTimer;
let simulatedOffset = null;
let hasLocalVoice = false;
let shown = 0;
let noiseFloor = 0.003;
let recent = [];
let recording = [];
let speechFrames = 0;
let quietFrames = 0;
let closed = false;

function status(next, text) {
  phase = next;
  byId("live-status").textContent = text;
}

function notice(text = "") {
  const box = byId("live-notice");
  box.textContent = text;
  box.hidden = !text;
}

function atTime() {
  return simulatedOffset === null ? null : new Date(Date.now() + simulatedOffset).toISOString();
}

async function jsonRequest(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
  });
  return responseJson(response);
}

async function responseJson(response) {
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "The call request failed.");
  return data;
}

function resetCapture() {
  recent = [];
  recording = [];
  speechFrames = 0;
  quietFrames = 0;
}

function stopMicrophone() {
  clearTimeout(silenceTimer);
  frames?.disconnect();
  mic?.disconnect();
  stream?.getTracks().forEach((track) => track.stop());
  resetCapture();
}

function stopSpeech() {
  speechRun++;
  if (output) {
    output.stop();
    output = null;
  }
  if (playback) {
    const finish = playback;
    playback = null;
    window.speechSynthesis.cancel();
    finish();
  }
}

function endLocally(text = "Call ended") {
  closed = true;
  clearInterval(transferTimer);
  stopMicrophone();
  stopSpeech();
  if (context && context.state !== "closed") context.close().catch(() => {});
  byId("live-end").hidden = true;
  target.disabled = !!transfer;
  status("ended", text);
}

function showRetailer(id) {
  const retailer = directory.find((entry) => entry.id === id);
  if (!retailer) return;
  byId("live-retailer").textContent = retailer.name;
  target.value = id;
  const info = byId("live-profile");
  info.replaceChildren();
  for (const [name, value] of [
    ["Contact", retailer.contact], ["City", retailer.city],
    ["Calling window", retailer.window + " IST"], ["Call language", retailer.language],
  ]) {
    const label = document.createElement("dt");
    label.textContent = name;
    const detail = document.createElement("dd");
    detail.textContent = value;
    if (name === "Contact") detail.id = "live-contact";
    info.append(label, detail);
  }
}

function showOrder(snapshot) {
  const order = snapshot.order;
  const lines = order?.items || snapshot.cart;
  const panel = byId("live-draft");
  const download = byId("live-order");
  byId("live-order-title").textContent = order ? "Confirmed order" : "Draft order";
  if (!lines?.length) {
    panel.textContent = "No order items yet.";
    download.hidden = true;
    return;
  }
  const table = document.createElement("table");
  const head = table.createTHead().insertRow();
  for (const name of ["Product", "Qty", "Unit", "Total"]) {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = name;
    head.append(cell);
  }
  const body = table.createTBody();
  for (const item of lines) {
    const row = body.insertRow();
    for (const field of [item.name + " " + item.pack, item.quantity,
      currency.format(item.price_paise / 100), currency.format(item.total_paise / 100)]) {
      row.insertCell().textContent = field;
    }
  }
  const footer = table.createTFoot().insertRow();
  const sum = lines.reduce((total, item) => total + item.total_paise, 0);
  footer.insertCell().textContent = "Grand total";
  const total = footer.insertCell();
  total.colSpan = 3;
  total.textContent = currency.format(sum / 100);
  panel.replaceChildren(table);
  download.hidden = !order;
  if (order) {
    download.href = "data:application/json;charset=utf-8," + encodeURIComponent(JSON.stringify(order, null, 2));
    download.download = order.order_id + ".json";
  }
}

async function refreshDashboard() {
  const at = atTime() || demo;
  const view = await jsonRequest("/api/overview" + (at ? "?at=" + encodeURIComponent(at) : ""));
  if (!directory.length) {
    directory = view.retailers;
    for (const retailer of directory) {
      const option = document.createElement("option");
      option.value = retailer.id;
      option.textContent = retailer.name + " (" + retailer.id + ")";
      target.append(option);
    }
  }
  const log = byId("live-records");
  const outcomes = view.call_logs.filter((entry) => entry.outcomes.length);
  const entries = [
    ...view.records.map((record) => [record.retailer, record.kind, record.status, record.details]),
    ...outcomes.map((record) => [record.retailer, "call", record.outcomes.join(", "), record]),
  ];
  log.replaceChildren();
  for (const [id, kind, state, details] of entries.slice(0, 16)) {
    const row = document.createElement("details");
    row.className = "record";
    const summary = document.createElement("summary");
    const name = directory.find((entry) => entry.id === id)?.name || id;
    summary.textContent = [name, kind, state].join(" · ").replaceAll("_", " ");
    const data = document.createElement("pre");
    data.textContent = JSON.stringify(details, null, 2);
    row.append(summary, data);
    log.append(row);
  }
  if (!entries.length) log.textContent = "No call records yet.";
}

function readTranscript(snapshot) {
  const transcript = byId("live-transcript");
  const spoken = [];
  for (let index = shown; index < snapshot.transcript.length; index++) {
    const message = snapshot.transcript[index];
    const turn = document.createElement("div");
    turn.className = "turn";
    turn.dataset.role = message.role;
    turn.lang = message.language;
    const label = document.createElement("span");
    label.className = "speaker";
    label.textContent = {agent: "Marico AI", retailer: "Retailer", representative: "Sales representative",
      system: "Call status"}[message.role];
    turn.append(label, document.createTextNode(message.text));
    transcript.append(turn);
    if (transfer ? message.role === "retailer" : ["agent", "representative"].includes(message.role)) {
      spoken.push([index, message]);
    }
  }
  shown = snapshot.transcript.length;
  transcript.scrollTop = transcript.scrollHeight;
  return spoken;
}

function useBrowserVoice(message, run) {
  const synthesizer = window.speechSynthesis;
  if (!synthesizer) return Promise.reject(new Error("No speaking voice is available on this device."));
  const utterance = new SpeechSynthesisUtterance(message.text);
  utterance.lang = "en-IN";
  utterance.voice = synthesizer.getVoices().find((voice) => voice.lang === utterance.lang) ||
    synthesizer.getVoices().find((voice) => voice.lang.split("-")[0] === "en") || null;
  return new Promise((resolve, reject) => {
    playback = resolve;
    utterance.onend = () => { playback = null; resolve(); };
    utterance.onerror = () => {
      playback = null;
      if (run === speechRun) reject(new Error("No speaking voice is available. Check the browser’s voice settings."));
      else resolve();
    };
    playbackStarted = performance.now();
    synthesizer.speak(utterance);
  });
}

async function say(index, message, run) {
  if (hasLocalVoice) {
    try {
      const response = await fetch(`/api/calls/${call.id}/speech/${index}`);
      if (response.ok) {
        const audio = await context.decodeAudioData(await response.arrayBuffer());
        if (closed || run !== speechRun) return;
        const source = context.createBufferSource();
        source.buffer = audio;
        source.connect(context.destination);
        output = source;
        await new Promise((resolve) => {
          source.onended = () => { if (output === source) output = null; resolve(); };
          playbackStarted = performance.now();
          source.start();
        });
        return;
      }
    } catch (error) {
      if (closed) return;
    }
  }
  if (run === speechRun) await useBrowserVoice(message, run);
}

async function apply(snapshot, historyOnly = false) {
  if (closed || (call && snapshot.revision < call.revision)) return;
  call = snapshot;
  if (snapshot.state === "ended") {
    stopMicrophone();
    byId("live-end").hidden = true;
  }
  const spoken = readTranscript(snapshot);
  showOrder(snapshot);
  if (snapshot.state === "ended" || snapshot.outcomes?.length) refreshDashboard().catch(() => {});
  if (spoken.length && !historyOnly) {
    resetCapture();
    status("speaking", transfer ? "Retailer speaking" : "AI speaking");
    const run = ++speechRun;
    playbackStarted = performance.now();
    try {
      for (const [index, message] of spoken) {
        await say(index, message, run);
        if (run !== speechRun || closed) return;
      }
    } catch (error) {
      notice(error.message);
    }
  }
  if (closed) return;
  if (snapshot.state === "ended") {
    endLocally(snapshot.order ? "Order confirmed" : "Call ended");
  } else {
    listen();
  }
}

function listen() {
  resetCapture();
  clearTimeout(silenceTimer);
  status("listening", !transfer && call.state === "transferred" ? "Sales representative transfer" : "Listening");
  if (call.state !== "transferred") silenceTimer = setTimeout(() => sendReply(), 18000);
}

function wave(samples, rate) {
  const count = samples.reduce((total, chunk) => total + chunk.length, 0);
  const buffer = new ArrayBuffer(44 + count * 2);
  const bytes = new DataView(buffer);
  function ascii(offset, value) {
    for (const [index, char] of [...value].entries()) bytes.setUint8(offset + index, char.charCodeAt(0));
  }
  ascii(0, "RIFF");
  bytes.setUint32(4, 36 + count * 2, true);
  ascii(8, "WAVEfmt ");
  bytes.setUint32(16, 16, true);
  bytes.setUint16(20, 1, true);
  bytes.setUint16(22, 1, true);
  bytes.setUint32(24, rate, true);
  bytes.setUint32(28, rate * 2, true);
  bytes.setUint16(32, 2, true);
  bytes.setUint16(34, 16, true);
  ascii(36, "data");
  bytes.setUint32(40, count * 2, true);
  let offset = 44;
  for (const chunk of samples) {
    for (const sample of chunk) {
      bytes.setInt16(offset, Math.round(Math.max(-1, Math.min(1, sample)) * 32767), true);
      offset += 2;
    }
  }
  return new Blob([buffer], {type: "audio/wav"});
}

function capture({rms, samples}) {
  if (closed || !call || !["listening", "speaking", "capturing"].includes(phase)) return;
  const threshold = Math.max(0.008, Math.min(0.045, noiseFloor * 3.2));
  if (phase === "capturing") {
    recording.push(samples);
    quietFrames = rms > threshold ? 0 : quietFrames + 1;
    if (quietFrames >= 43 || recording.length >= 1150) sendReply(wave(recording, context.sampleRate));
    return;
  }
  const speaking = phase === "speaking";
  if (!speaking && rms < threshold) noiseFloor = noiseFloor * 0.98 + rms * 0.02;
  recent.push(samples);
  if (recent.length > 25) recent.shift();
  const loud = rms >= threshold * (speaking ? 2.6 : 1);
  speechFrames = loud && (!speaking || performance.now() - playbackStarted > 170) ? speechFrames + 1 : 0;
  if (speechFrames >= (speaking ? 10 : 3)) {
    clearTimeout(silenceTimer);
    if (speaking) stopSpeech();
    recording = recent.slice();
    quietFrames = 0;
    status("capturing", "Hearing retailer");
  }
}

async function sendReply(audio) {
  if (closed || !call || !["capturing", "listening"].includes(phase)) return;
  clearTimeout(silenceTimer);
  resetCapture();
  notice();
  status("processing", "Processing reply…");
  const revision = call.revision;
  const at = atTime();
  try {
    let next;
    if (audio) {
      const query = new URLSearchParams({revision});
      if (transfer) query.set("role", "representative");
      if (at) query.set("at", at);
      next = await responseJson(await fetch(`/api/calls/${call.id}/audio?${query}`, {method: "POST", body: audio}));
    } else {
      next = await jsonRequest("/api/calls/" + call.id, {revision, at, silence: true});
    }
    await apply(next);
  } catch (error) {
    if (closed) return;
    notice(error.message + " You can repeat your reply.");
    listen();
  }
}

function enableSound() {
  if (context.state === "running") return Promise.resolve();
  return new Promise((resolve) => {
    const enable = () => context.resume().catch(() => {});
    const ready = () => {
      if (context.state !== "running") return;
      context.removeEventListener("statechange", ready);
      window.removeEventListener("pointerdown", enable);
      window.removeEventListener("keydown", enable);
      resolve();
    };
    context.addEventListener("statechange", ready);
    window.addEventListener("pointerdown", enable);
    window.addEventListener("keydown", enable);
    enable();
    setTimeout(() => {
      if (context.state === "suspended") notice("Click anywhere in the call window once to enable sound.");
    }, 600);
  });
}

async function start(retailer = null) {
  closed = false;
  call = null;
  shown = 0;
  simulatedOffset = null;
  noiseFloor = 0.003;
  byId("live-clock").hidden = true;
  byId("live-transcript").replaceChildren();
  target.disabled = true;
  showOrder({});
  notice();
  status("preparing", "Preparing audio…");
  try {
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext || !window.AudioWorkletNode) {
      throw new Error("Open the loopback address in a browser with microphone support.");
    }
    stream = await navigator.mediaDevices.getUserMedia({
      audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true},
    });
    if (closed) { stopMicrophone(); return; }
    context = new AudioContext({sampleRate: 16000});
    await context.audioWorklet.addModule("/voice-capture.js");
    mic = context.createMediaStreamSource(stream);
    frames = new AudioWorkletNode(context, "microphone-frames", {numberOfOutputs: 0});
    frames.port.onmessage = ({data}) => capture(data);
    mic.connect(frames);
    await enableSound();
    if (closed) return;
    notice();
    let incoming;
    if (transfer) {
      status("connecting", "Joining transfer…");
      const snapshot = await jsonRequest("/api/calls/" + transfer);
      if (snapshot.state !== "transferred") throw new Error("This transfer has ended.");
      incoming = {call: snapshot, local_speaker: true};
    } else {
      status("dialing", "AI dialing…");
      incoming = await jsonRequest("/api/dial", {retailer, at: demo});
    }
    if (closed) {
      await jsonRequest("/api/calls/" + incoming.call.id, {action: "disconnect", at: incoming.demo_at});
      return;
    }
    if (incoming.demo_at) {
      simulatedOffset = Date.parse(incoming.demo_at) - Date.now();
      const clock = new Intl.DateTimeFormat("en-IN", {timeZone: "Asia/Kolkata", dateStyle: "medium",
        timeStyle: "short"}).format(new Date(incoming.demo_at));
      byId("live-clock").textContent = "Demo time · " + clock + " IST";
      byId("live-clock").hidden = false;
    }
    showRetailer(incoming.call.retailer);
    byId("live-end").hidden = false;
    hasLocalVoice = incoming.local_speaker;
    await apply(incoming.call, !!transfer);
    if (!closed) {
      transferTimer = setInterval(async () => {
        if (call?.state !== "transferred" || phase !== "listening") return;
        try {
          const snapshot = await jsonRequest("/api/calls/" + call.id);
          if (phase === "listening" && snapshot.revision > call.revision) await apply(snapshot);
        } catch (error) { notice(error.message); }
      }, 2000);
    }
  } catch (error) {
    const message = error.name === "NotAllowedError" ? "Allow microphone access in the browser’s site controls, then reload." :
      error.name === "NotFoundError" ? "Connect a microphone or select a system input device, then reload." : error.message;
    endLocally("Call could not start");
    notice(message);
  }
}

byId("live-end").addEventListener("click", async () => {
  if (closed || !call) return;
  endLocally();
  try { await jsonRequest("/api/calls/" + call.id, {action: "end", at: atTime()}); }
  catch (error) { notice(error.message); }
});
window.addEventListener("pagehide", () => {
  if (!closed && call && call.state !== "ended") {
    navigator.sendBeacon("/api/calls/" + call.id,
      new Blob([JSON.stringify({action: "disconnect", at: atTime()})], {type: "application/json"}));
  }
  if (!closed) endLocally();
});
target.addEventListener("change", () => {
  if (closed && !transfer) start(target.value || null);
});

refreshDashboard().catch((error) => notice(error.message))
  .then(() => start(params.get("retailer")));
