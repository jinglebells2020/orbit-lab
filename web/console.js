import {createOrb} from "./orb.js";
import {renderEquipment} from "./equipment.js";
import {initLab, updateLab} from "./lab.js";

const byId = (id) => document.getElementById(id);
const query = (selector) => document.querySelector(selector);
const clock = new Intl.DateTimeFormat(undefined, {hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false});
const defaultMessage = byId("messages").firstElementChild.cloneNode(true);
const instrumentCards = [...document.querySelectorAll("[data-instrument]")];
let socket;
let state;
let mic;
let notice;
let reconnect;
let pendingUntil;
let previousTranscript;
let previousLog;
let previousCaptures;
let writesOnly = false;
let activeView;
let expiredPrompt;
let remotePlayout;
let shownToken;
let shownAt = 0;
const CONFIRM_GUARD_MS = 600;
const updateOrb = createOrb(byId("orb"), voiceLevel);

// While the orb is drawn on the scope, the bridge moves it with the same phase, feeling and voice level as this one.
let orbFeel = {phase: "ready", feeling: "neutral", accent: .5};
setInterval(() => {
  if (!state?.bench?.scope_orb || socket?.bufferedAmount > 16384) return;
  const voice = orbFeel.phase === "confirm" ? null : voiceLevel(orbFeel.phase);
  send("orb.motion", {...orbFeel, level: voice?.level || 0, attack: voice?.attack || 0});
}, 50);

function voiceLevel(phase) {
  const meter = phase === "hearing" ? mic?.inputMeter : phase === "speaking" ? mic?.outputMeter : null;
  if (!meter) {
    if (phase !== "speaking" || !remotePlayout || remotePlayout.turn !== state?.bench.expression_turn) return null;
    const fade = Math.max(0, 1 - Math.max(0, performance.now() - remotePlayout.at - 140) / 280);
    return {level: remotePlayout.level * fade, attack: remotePlayout.attack * fade};
  }
  const samples = mic.levelBuffer;
  meter.getFloatTimeDomainData(samples);
  let sum = 0, differenceEnergy = 0, previous = samples[0];
  for (const sample of samples) {
    sum += sample * sample;
    differenceEnergy += (sample - previous) ** 2;
    previous = sample;
  }
  const level = Math.min(1, 4 * Math.sqrt(sum / samples.length));
  const attack = Math.min(1, level * .75 * Math.sqrt(differenceEnergy / Math.max(.0001, sum)));
  return {level, attack};
}

function selectView() {
  const views = [...document.querySelectorAll("[data-view]")];
  const name = location.hash.slice(1);
  activeView = views.some(view => view.dataset.view === name) ? name : "console";
  for (const view of views) view.hidden = view.dataset.view !== activeView;
  for (const link of document.querySelectorAll("nav a")) {
    if (link.hash === "#" + activeView) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  byId(activeView === "console" ? "console-review" : "global-review").append(byId("confirmation"));
  if (state) render();
  if (activeView === "activity") {
    const messages = byId("messages");
    messages.scrollTop = messages.scrollHeight;
  }
  window.scrollTo(0, 0);
}

function send(type, payload = {}) {
  if (socket?.readyState !== WebSocket.OPEN) return false;
  socket.send(JSON.stringify({type, ...payload}));
  return true;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function displayNumber(value, places, multiplier = 1) {
  return value == null ? "—" : (Number(value) * multiplier).toFixed(places);
}

function statusLine(id, value, active) {
  const node = byId(id);
  node.classList.toggle(id === "transport" ? "online" : "active", active);
  const label = id === "transport" ? element("span", value, "sr-only") : document.createTextNode(value);
  node.replaceChildren(element("i", undefined, "dot"), label);
  node.title = value;
}

function flash(message) {
  notice = message;
  render();
}

function renderTranscript(rows) {
  const key = JSON.stringify(rows);
  if (key === previousTranscript) return;
  previousTranscript = key;
  const messages = byId("messages");
  if (rows.length === 0) {
    messages.replaceChildren(defaultMessage.cloneNode(true));
    return;
  }
  const roles = {user: "You", assistant: "Bench partner", system: "Bridge"};
  messages.replaceChildren(...rows.map((row) => {
    const message = element("div", undefined, `message ${row.role}`);
    message.append(element("strong", roles[row.role]), element("p", row.text));
    return message;
  }));
  messages.scrollTop = messages.scrollHeight;
}

function renderJournal(rows) {
  const key = `${writesOnly}:${rows.at(-1)?.seq ?? 0}`;
  if (key === previousLog) return;
  previousLog = key;
  const last = rows.findLast((row) => row.direction === "WRITE");
  byId("last-command").textContent = last ? `Last write · ${last.text}` : "No writes yet";
  const visible = rows.filter((row) => !writesOnly || row.direction === "WRITE").reverse();
  if (!visible.length) {
    const empty = element("td", writesOnly ? "Confirmed instrument writes will appear here." : "Waiting for instrument traffic.");
    empty.colSpan = 5;
    const row = element("tr");
    row.append(empty);
    byId("journal-rows").replaceChildren(row);
    return;
  }
  byId("journal-rows").replaceChildren(...visible.map((entry) => {
    const row = element("tr", undefined, entry.direction.toLowerCase());
    const event = element("td");
    event.append(element("span", entry.direction));
    row.append(
      element("td", clock.format(new Date(entry.at))), element("td", entry.device),
      event, element("td", entry.text), element("td", entry.reply ?? "—"),
    );
    return row;
  }));
}

// Keep the bridge's exact wording and punctuation when emphasizing its settings.
const readbackValue = /(\bchannel \d+\b|[+-]?\d+(?:\.\d+)?\s+(?:hertz|(?:milli)?volts?(?: peak to peak)?|(?:milli)?amps?|ohms?|seconds?)(?: per division)?\b)/gi;

function updateDeadline() {
  if (!state) return;
  const pending = state.bench.pending;
  const seconds = pending ? Math.ceil((pendingUntil - performance.now()) / 1000) : 0;
  const card = byId("confirmation");
  const wasVisible = !card.hidden;
  card.hidden = !pending || seconds <= 0 || socket?.readyState !== WebSocket.OPEN;
  if (pending && seconds <= 0) expiredPrompt = pending.prompt;
  if (wasVisible && card.hidden) renderPhase();
  if (card.hidden) return;
  const prompt = byId("confirmation-text");
  if (prompt.textContent !== pending.prompt) {
    const parts = pending.prompt.split(readbackValue);
    prompt.replaceChildren(...parts.map((part, index) =>
      index % 2 === 1 ? element("strong", part) : document.createTextNode(part)));
  }
  const device = state.bench.audio_device;
  let instruction = pending.token ? "Check the values, then confirm or cancel" : "Pending on the requesting controller";
  if (device) {
    const where = device === "Browser" && mic ? "" : ` on ${device === "Browser" ? "the active browser" : device}`;
    instruction = pending.armed ? `Listening for “yes” or “cancel”${where}` : `Reading back${where}…`;
  }
  const cue = byId("approval-cue");
  if (cue.textContent !== instruction) cue.textContent = instruction;
  const timer = byId("deadline");
  timer.hidden = !pending.armed;
  if (pending.armed) {
    const remaining = `${seconds} s`;
    if (timer.textContent !== remaining) timer.textContent = remaining;
  }
  // Only the screen that asked gets the token, so only it can approve here.
  if (pending.token !== shownToken) {
    shownToken = pending.token;
    shownAt = performance.now();
  }
  byId("readback-actions").hidden = !pending.token;
  byId("confirm-change").disabled = !pending.armed || performance.now() - shownAt < CONFIRM_GUARD_MS;
}

const headings = {
  ready: "Start voice", offline: "Bridge offline", connecting: "Connecting…",
  listening: "Listening", hearing: "Hearing you", thinking: "Working…",
  speaking: "Speaking", confirm: "Confirm change", error: "Voice connection error",
};

function renderPhase() {
  const bench = state?.bench;
  let phase = "ready";
  const voice = bench?.voice;
  const pending = bench?.pending && pendingUntil > performance.now();
  const last = bench?.transcript.at(-1);
  const reply = last && last.role !== "user" && last.text !== expiredPrompt ? last.text : "";
  if (socket?.readyState !== WebSocket.OPEN || !state) {
    phase = socket?.readyState === WebSocket.CONNECTING ? "connecting" : "offline";
  } else if (pending) {
    phase = "confirm";
  } else if (voice && Object.hasOwn(headings, voice)) {
    phase = voice;
  } else if (mic) {
    phase = "connecting";
  }
  const showReply = ["ready", "speaking", "listening", "error"].includes(phase);
  let text = showReply ? (notice || reply || headings[phase]) : headings[phase];
  if (phase === "ready") {
    text = notice || reply || (state.key_configured ? "Start voice" : "Add an API key on the bridge to start voice.");
  } else if (!mic && bench?.audio_device && (!showReply || !reply) && phase !== "offline" && phase !== "confirm") {
    const device = bench.audio_device === "Browser" ? "another browser" : bench.audio_device;
    text = `${headings[phase]} on ${device}`;
  }
  const lastAudio = mic?.playout;
  const local = lastAudio && (!Number.isInteger(lastAudio.turn) || lastAudio.turn === bench?.expression_turn) ? lastAudio : null;
  const observer = remotePlayout?.turn === bench?.expression_turn ? remotePlayout : null;
  let feeling = "neutral", accent = .5;
  let visualPhase = phase;
  if (phase === "confirm") feeling = "focused";
  else if (phase === "error") feeling = "concerned";
  else if (bench?.fault && !["offline", "connecting"].includes(phase)) {
    feeling = "concerned";
    visualPhase = "fault";
  } else if (phase === "speaking" || (phase === "listening" && reply)) {
    const playout = phase === "speaking" ? (local || observer) : null;
    const cues = playout?.cues || bench.expression_cues;
    const progress = phase === "listening" ? 1 : (playout?.progress || 0);
    const cue = Array.isArray(cues) ? cues.findLast(item => Number.isFinite(item.at) && item.at <= progress) : null;
    feeling = cue?.expression || playout?.expression || bench.expression || last?.expression || "neutral";
    accent = cue?.accent ?? .5;
  } else if (phase === "thinking") feeling = "thoughtful";
  updateOrb(visualPhase, feeling, bench?.expression_turn, accent);
  orbFeel = {phase: visualPhase, feeling, accent, turn: bench?.expression_turn};
  byId("orb").dataset.phase = visualPhase;
  byId("voice-status").hidden = phase === "confirm";
  if (byId("voice-text").textContent !== text) byId("voice-text").textContent = text;
}

function render() {
  const connected = socket?.readyState === WebSocket.OPEN && !!state;
  statusLine("transport", connected ? "Bridge online" : "Bridge offline", connected);
  renderPhase();
  if (!state) return;
  const {bench, key_configured: keyConfigured} = state;
  byId("mode").textContent = bench.hardware ? "Hardware" : "Simulation";
  byId("voltage").textContent = displayNumber(connected ? bench.volts : null, 2);
  const voltage = connected ? Math.min(5, Math.max(0, Number(bench.volts))) : 0;
  byId("range").style.width = `${voltage * 20}%`;
  query(".range").hidden = !connected || bench.volts == null;
  query(".range").setAttribute("aria-valuenow", voltage);
  statusLine("output", !connected || bench.output == null ? "Unknown" : bench.output ? "On" : "Off", connected && bench.output === true);
  byId("current").textContent = displayNumber(connected ? bench.current : null, 2, 1000);
  byId("limit").textContent = displayNumber(connected ? bench.limit : null, 0, 1000);
  byId("measurement").textContent = connected && bench.current_at ? `Sampled at ${clock.format(new Date(bench.current_at))}` : "";
  byId("fault").textContent = connected && bench.fault ? "Writes locked" : "";
  const micButton = byId("mic");
  const micLabel = mic ? "Stop voice" : "Start voice";
  micButton.disabled = !connected || !keyConfigured || !mic && !!bench.audio_device;
  micButton.setAttribute("aria-pressed", Boolean(mic));
  micButton.setAttribute("aria-label", micLabel);
  micButton.title = !keyConfigured ? "Set OPENAI_API_KEY on the local bridge to use voice."
    : !mic && bench.audio_device ? `Voice active on ${bench.audio_device}` : micLabel;
  const devices = new Set(bench.devices);
  const errors = bench.device_errors ?? {};
  const off = byId("off");
  off.hidden = !(connected && (devices.has("supply") || !bench.hardware));
  off.disabled = !connected;
  off.classList.toggle("live", bench.output === true);
  const pendingNow = bench.pending && pendingUntil > performance.now();
  byId("composer").hidden = !connected || !!mic || !!bench.audio_device || !!pendingNow;
  // Only the browser's own input can be chosen here; the CoreS3 relay uses its own microphone.
  byId("mic-picker").hidden = !connected || !keyConfigured || (!mic && !!bench.audio_device);
  const locked = new Set(bench.locked_devices);
  if (bench.fault) locked.add("supply");
  byId("supply").hidden = bench.hardware && !devices.has("supply") && !errors.supply;
  byId("supply-title").textContent = bench.hardware
    ? (bench.device_models?.supply || (devices.has("supply") ? "E36104A" : "Supply unavailable")) : "Simulated supply";
  for (const card of instrumentCards) {
    const device = card.dataset.instrument;
    card.hidden = !devices.has(device) && !errors[device];
    const model = card.querySelector(".device-model");
    model.textContent = bench.device_models?.[device] || "";
    model.hidden = !model.textContent;
    const status = !connected ? "Bridge offline" : errors[device] ? "Offline · " + errors[device]
      : locked.has(device) ? "Writes locked"
      : device === "dmm" && bench.dmm_programming === false ? "Read only"
      : bench.hardware ? "Connected" : "Simulated";
    card.querySelector(".device-state").textContent = status;
  }
  const hasExamples = instrumentCards.some(card => !card.hidden);
  byId("instrument-guide").hidden = query(".instrument-list").hidden = !hasExamples;
  for (const example of document.querySelectorAll("[data-capture]")) {
    const device = example.dataset.capture;
    example.hidden = !devices.has(device) || (device === "scope" && bench.scope_screenshot === false);
  }
  byId("footer-mode").textContent = bench.hardware ? "Local hardware bridge" : "Simulated instruments";
  renderEquipment(bench, connected);
  const count = devices.size;
  byId("footer-devices").hidden = Array.isArray(bench.tools);
  byId("footer-devices").textContent = connected
    ? `${count} instrument${count === 1 ? "" : "s"} ${bench.hardware ? "connected" : "simulated"}`
    : "Bridge offline";
  renderTranscript(bench.transcript);
  renderJournal(bench.journal);
  renderCaptures(bench.captures ?? []);
  updateDeadline();
}

function renderCaptures(captures) {
  const key = captures[0]?.name ?? "";
  if (key === previousCaptures) return;
  previousCaptures = key;
  const list = byId("capture-list");
  if (!captures.length) {
    list.replaceChildren(element("li", "Saved instrument images and bench snapshots appear here."));
    return;
  }
  list.replaceChildren(...captures.map((entry) => {
    const item = element("li");
    const title = entry.name.startsWith("generator-") ? "Generator screenshot" : entry.kind === "bmp" ? "Scope screenshot" : "Bench snapshot";
    const link = element("a", `${title}, ${entry.kind.toUpperCase()}`);
    link.href = `/api/captures/${encodeURIComponent(entry.name)}`;
    link.download = entry.name;
    item.append(link, element("span", clock.format(new Date(entry.at))));
    return item;
  }));
}

// The browser input to listen on. "" is the system default. Remembered in this browser.
const MIC_KEY = "bench.microphone";
let micChoice = localStorage.getItem(MIC_KEY) || "";

async function listMicrophones() {
  if (!navigator.mediaDevices?.enumerateDevices) return;
  const devices = (await navigator.mediaDevices.enumerateDevices()).filter((device) => device.kind === "audioinput");
  const fallback = devices.find((device) => device.deviceId === "default");
  const inputs = devices.filter((device) => device.deviceId && !["default", "communications"].includes(device.deviceId));
  // Names appear once the browser has microphone permission; until then the inputs are only numbered.
  const name = fallback?.label?.replace(/^Default\s*-\s*/, "");
  const options = [new Option(name ? `System default (${name})` : "System default", "")];
  inputs.forEach((device, index) => options.push(new Option(device.label || `Microphone ${index + 1}`, device.deviceId)));
  const select = byId("mic-input");
  select.replaceChildren(...options);
  select.value = inputs.some((device) => device.deviceId === micChoice) ? micChoice : "";
}

function micConstraints(deviceId) {
  return {audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true,
                  ...(deviceId ? {deviceId: {exact: deviceId}} : {})}};
}

async function openMicrophone() {
  try {
    return await navigator.mediaDevices.getUserMedia(micConstraints(micChoice));
  } catch (error) {
    if (!micChoice || !["OverconstrainedError", "NotFoundError"].includes(error.name)) throw error;
    // The chosen mic is unplugged. Listen on the default for now; the choice comes back when it's plugged in again.
    flash("That microphone isn't connected. Using the system default for now.");
    return navigator.mediaDevices.getUserMedia(micConstraints(""));
  }
}

// Swap the input under a running voice session: the bridge keeps listening, only the source changes.
async function switchMicrophone() {
  const session = mic;
  if (!session?.context || !session.source) return;
  try {
    const stream = await openMicrophone();
    if (mic !== session) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    const source = session.context.createMediaStreamSource(stream);
    session.source.disconnect();
    source.connect(session.inputMeter);
    session.stream.getTracks().forEach((track) => track.stop());
    session.stream = stream;
    session.source = source;
    listMicrophones();
  } catch (error) {
    flash(error.name === "NotAllowedError" ? "Microphone permission was denied." : "Could not switch the microphone.");
  }
}

function stopMic(tellBridge = true) {
  if (tellBridge) send("voice.stop");
  if (!mic) return;
  const previous = mic;
  mic = undefined;
  previous.stream?.getTracks().forEach((track) => track.stop());
  if (previous.context) previous.context.close().catch(() => {});
  render();
}

async function startMic() {
  if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) {
    flash("Microphone access needs HTTPS or localhost.");
    return;
  }
  notice = undefined;
  const session = {blocked: new Set(), node: undefined};
  mic = session;
  render();
  try {
    session.context = new AudioContext({sampleRate: 24000, latencyHint: "interactive"});
    await session.context.resume();
    const stream = await openMicrophone();
    if (mic !== session) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    session.stream = stream;
    await session.context.audioWorklet.addModule("/pcm.js");
    if (mic !== session) return;
    const node = new AudioWorkletNode(session.context, "bench-pcm", {outputChannelCount: [1]});
    session.node = node;
    session.inputMeter = session.context.createAnalyser();
    session.outputMeter = session.context.createAnalyser();
    session.inputMeter.fftSize = session.outputMeter.fftSize = 256;
    session.levelBuffer = new Float32Array(256);
    session.source = session.context.createMediaStreamSource(stream);
    session.source.connect(session.inputMeter).connect(node);
    listMicrophones();                     // permission is granted now, so the inputs have names
    node.connect(session.outputMeter).connect(session.context.destination);
    node.port.onmessage = ({data}) => {
      if (mic !== session) return;
      if (data.type === "input") {
        const bytes = new Uint8Array(data.pcm);
        if (socket?.bufferedAmount < 65536) {
          send("audio.input", {data: btoa(String.fromCharCode(...bytes))});
        }
      } else if (data.type === "progress" && session.playout?.tag === data.tag) {
        const playout = session.playout;
        const duration = playout.total || Math.max(playout.received, playout.estimate);
        playout.played = data.samples;
        playout.progress = Math.max(playout.progress, Math.min(1, data.samples / Math.max(1, duration)));
        renderPhase();
        if (socket?.bufferedAmount < 65536) {
          send("audio.progress", {tag: data.tag, samples: data.samples, level: data.level, attack: data.attack});
        }
      } else if (data.type === "played") {
        const latency = session.context.baseLatency + (session.context.outputLatency || 0.08);
        setTimeout(() => {
          if (mic === session && !session.blocked.has(data.tag)) {
            send("audio.played", {tag: data.tag, samples: data.samples});
          }
        }, Math.ceil(latency * 1000));
      }
    };
    if (!send("voice.start", {source: "browser"})) throw new Error("Bridge disconnected.");
  } catch (error) {
    if (mic === session) {
      stopMic();
      flash(error.name === "NotAllowedError" ? "Microphone permission was denied." : "Could not start the microphone.");
    }
  }
}

function onMessage(socketMessage) {
  const message = JSON.parse(socketMessage.data);
  if (message.type === "state") {
    state = message;
    if (state.bench.voice !== "speaking") {
      remotePlayout = undefined;
      if (mic?.playout && mic.playout.total && mic.playout.played >= mic.playout.total) mic.playout = undefined;
    } else if (remotePlayout?.turn !== state.bench.expression_turn) remotePlayout = undefined;
    pendingUntil = performance.now() + (state.bench.pending?.deadline_ms ?? 0);
    render();
    updateLab(state);
  } else if (message.type === "voice.progress" && !mic && state?.bench.voice === "speaking"
      && message.turn === state.bench.expression_turn && Number.isFinite(message.progress)) {
    remotePlayout = {turn: message.turn, progress: Math.max(0, Math.min(1, message.progress)),
      level: Number(message.level) || 0, attack: Number(message.attack) || 0, at: performance.now()};
    renderPhase();
  } else if (message.type === "notice") {
    if (mic && state?.bench.audio_device !== "Browser") stopMic(false);
    flash(message.text);
  } else if (message.type === "voice.closed") {
    stopMic(false);
  } else if (mic?.node) {
    if (message.type === "voice.ready") {
      mic.node.port.postMessage({type: "ready"});
    } else if (message.type === "audio.clear") {
      if (mic.playout?.tag === message.tag) mic.playout = undefined;
      mic.blocked.add(message.tag);
      if (mic.blocked.size > 32) mic.blocked.delete(mic.blocked.values().next().value);
      mic.node.port.postMessage({type: "clear", tag: message.tag});
    } else if (!mic.blocked.has(message.tag)) {
      if (message.type === "audio.chunk") {
        if (mic.playout?.tag !== message.tag) {
          const words = state?.bench.transcript.at(-1)?.text.trim().split(/\s+/).length || 1;
          mic.playout = {tag: message.tag, expression: message.expression, cues: message.expression_cues,
            turn: message.expression_turn, estimate: message.estimated_samples || Math.max(12000, words * 8100),
            received: 0, played: 0, progress: 0, total: 0};
          renderPhase();
        }
        const pcm = Uint8Array.from(atob(message.data), (char) => char.charCodeAt(0)).buffer;
        mic.playout.received += pcm.byteLength / 2;
        mic.node.port.postMessage({type: "chunk", tag: message.tag, pcm}, [pcm]);
      } else if (message.type === "audio.end") {
        if (mic.playout?.tag === message.tag) mic.playout.total = message.samples || mic.playout.received;
        mic.node.port.postMessage({type: "end", tag: message.tag});
      }
    }
  }
}

function connect() {
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  socket = new WebSocket(`${protocol}//${location.host}/ws`);
  if (state) render();
  socket.addEventListener("message", onMessage);
  socket.addEventListener("close", () => {
    stopMic(false);
    remotePlayout = undefined;
    render();
    clearTimeout(reconnect);
    reconnect = setTimeout(connect, 1500);
  });
}

byId("mic").addEventListener("click", () => {
  if (mic) stopMic();
  else startMic();
});
byId("mic-input").addEventListener("change", (event) => {
  micChoice = event.target.value;
  if (micChoice) localStorage.setItem(MIC_KEY, micChoice);
  else localStorage.removeItem(MIC_KEY);
  if (mic?.source) switchMicrophone();
});
navigator.mediaDevices?.addEventListener?.("devicechange", listMicrophones);
listMicrophones();
for (const controls of ["all", "writes"]) {
  byId(controls).addEventListener("click", () => {
    writesOnly = controls === "writes";
    byId("all").setAttribute("aria-pressed", !writesOnly);
    byId("writes").setAttribute("aria-pressed", writesOnly);
    if (state) renderJournal(state.bench.journal);
  });
}
byId("composer").addEventListener("submit", (event) => {
  event.preventDefault();
  const input = byId("command");
  const value = input.value.trim();
  if (value && send("command", {text: value})) {
    input.value = "";
    notice = undefined;
    render();
  }
});
byId("off").addEventListener("click", () => {
  notice = undefined;
  send("output.off");
});
for (const [id, approved] of [["confirm-change", true], ["cancel-change", false]]) {
  byId(id).addEventListener("click", () => {
    const token = state?.bench.pending?.token;
    if (!token || (approved && performance.now() - shownAt < CONFIRM_GUARD_MS)) return;
    send("confirmation.respond", {token, approved});
  });
}
initLab({send});
window.addEventListener("hashchange", selectView);
selectView();
setInterval(updateDeadline, 200);
connect();
