"""The voice tester's browser page (Phase 9.3, Step 5).

Server-rendered HTML with inline JS, deliberately — not a third build
toolchain beside `widget/` and `admin/`. There is nothing to embed here: this
page is never pasted into a client's site, it is only ever served by us at
`/test/{token}`, so it has no frozen `<script>` contract to keep and no
bundle to version. `plans/phase10.md` item 13 already made the "ride an
existing toolchain rather than add one" call for the avatar; a page with no
dependencies doesn't even need that much.

The AudioWorklet is loaded from a Blob URL for the same reason: an
`addModule()` needs a *URL*, and inlining one avoids serving a second static
file that would then need its own cache-header decision (see the `/widget.js`
`immutable` gotcha, which cost a live debugging session).

Two sample rates, two AudioContexts: capture is pinned to 16kHz and playback
to 24kHz, both taken from the `ready` handshake rather than hardcoded, so
changing `app/voice/audio.py` never means editing this file.
"""

from __future__ import annotations

import html
import json
import re

_PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>__TITLE__</title>
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <style>
    :root {
      color-scheme: dark;
      --bg: #070b12; --panel: #0d1420; --line: #1c2636; --ink: #e6edf5; --muted: #8a97a8;
      --accent: __ACCENT__; --listen: #ef4444; --think: #f59e0b; --speak: #22c55e;
    }
    * { box-sizing: border-box; }
    html, body { background: var(--bg); }
    body {
      margin: 0; min-height: 100vh; color: var(--ink);
      font-family: "Inter", system-ui, -apple-system, "Segoe UI", sans-serif;
      background:
        radial-gradient(60rem 30rem at 50% -10rem,
          color-mix(in srgb, var(--accent) 22%, transparent), transparent),
        var(--bg);
      display: flex; justify-content: center; padding: 2rem 1rem;
    }
    .shell { width: 100%; max-width: 40rem; display: flex; flex-direction: column; gap: 1rem; }
    .banner {
      border: 1px solid var(--line); background: #111a28; color: var(--muted);
      border-radius: 12px; padding: .6rem .9rem; font-size: .85rem; line-height: 1.45;
    }
    .banner.draft { border-color: #b4530966; background: #78350f33; color: #fbbf24; }
    header { text-align: center; padding-top: .5rem; }
    .brand {
      width: 3rem; height: 3rem; border-radius: 14px; margin: 0 auto .75rem;
      display: grid; place-items: center; font-weight: 700; font-size: 1.25rem;
      background: var(--accent); color: #fff;
    }
    h1 { font-size: 1.5rem; margin: 0; letter-spacing: -.01em; }
    .sub { color: var(--muted); margin: .35rem 0 0; font-size: .95rem; }
    .card {
      background: var(--panel); border: 1px solid var(--line); border-radius: 20px;
      padding: 1.5rem 1.25rem 1.25rem; box-shadow: 0 20px 60px #0008;
    }
    .stage { display: flex; flex-direction: column; align-items: center; gap: .9rem; }
    #talk {
      position: relative; width: 8.5rem; height: 8.5rem; border-radius: 50%;
      border: 0; cursor: pointer; color: #fff; font: inherit;
      background: radial-gradient(circle at 35% 30%,
        color-mix(in srgb, var(--accent) 70%, #fff), var(--accent));
      transition: transform .15s ease, background .3s ease;
      display: grid; place-items: center;
    }
    #talk:hover:not(:disabled) { transform: scale(1.03); }
    #talk:disabled { opacity: .5; cursor: default; }
    #talk svg { width: 2.6rem; height: 2.6rem; }
    #talk.live { background: radial-gradient(circle at 35% 30%, #f87171, #b91c1c); }
    #talk::after {
      content: ""; position: absolute; inset: -10px; border-radius: 50%;
      border: 2px solid transparent; pointer-events: none;
    }
    body.listening #talk::after {
      border-color: var(--listen); animation: pulse 1.6s ease-out infinite;
    }
    body.thinking #talk::after {
      border-color: var(--think) transparent var(--think) transparent;
      animation: spin 1.1s linear infinite;
    }
    body.speaking #talk::after {
      border-color: var(--speak); animation: pulse 1s ease-out infinite;
    }
    @keyframes pulse {
      from { transform: scale(.95); opacity: 1; }
      to { transform: scale(1.25); opacity: 0; }
    }
    @keyframes spin { to { transform: rotate(360deg); } }
    #talkLabel { font-weight: 600; font-size: .95rem; }
    #state {
      display: flex; align-items: center; gap: .45rem; color: var(--muted); font-size: .9rem;
    }
    .dot { width: .55rem; height: .55rem; border-radius: 50%; background: #475569; }
    .dot.listening { background: var(--listen); }
    .dot.thinking { background: var(--think); }
    .dot.speaking { background: var(--speak); }
    .controls { display: flex; gap: .5rem; flex-wrap: wrap; justify-content: center; }
    button.ghost, select {
      font: inherit; font-size: .85rem; border-radius: 999px; border: 1px solid var(--line);
      background: #111a28; color: #cbd5e1; padding: .45rem .9rem; cursor: pointer;
    }
    button.ghost:disabled { opacity: .4; cursor: default; }
    #log {
      margin-top: 1.25rem; border-top: 1px solid var(--line); padding-top: 1rem;
      max-height: 24rem; min-height: 6rem; overflow-y: auto;
      display: flex; flex-direction: column; gap: .6rem;
    }
    #log:empty::before {
      content: "Your conversation will appear here."; color: #4b5869; font-size: .9rem;
      text-align: center; margin: auto;
    }
    .turn { display: flex; flex-direction: column; gap: .45rem; }
    .said, .reply {
      max-width: 85%; padding: .6rem .85rem; border-radius: 16px;
      line-height: 1.45; font-size: .95rem;
    }
    .said:empty, .reply:empty, .turn-err:empty, .metrics:empty { display: none; }
    .said {
      align-self: flex-end; background: var(--accent); color: #fff;
      border-bottom-right-radius: 4px;
    }
    .said.interim { opacity: .6; font-style: italic; }
    .reply { align-self: flex-start; background: #172133; border-bottom-left-radius: 4px; }
    .tools { display: flex; flex-direction: column; gap: .3rem; align-self: flex-start; }
    .tools:empty { display: none; }
    .tool {
      display: flex; align-items: center; gap: .45rem; font-size: .75rem;
      padding: .28rem .65rem; border-radius: 999px; border: 1px dashed #334155; color: var(--muted);
    }
    .tool code { font-family: ui-monospace, Menlo, Consolas, monospace; color: var(--ink); }
    .tool .via { opacity: .75; }
    .tool .ms { opacity: .6; font-variant-numeric: tabular-nums; }
    .tool .ti { width: .8rem; height: .8rem; display: inline-grid; place-items: center; }
    .tool.running .ti {
      border: 2px solid var(--think); border-right-color: transparent; border-radius: 50%;
      animation: spin .8s linear infinite;
    }
    .tool.ok .ti { color: var(--speak); }
    .tool.error .ti { color: var(--listen); }
    .err { color: #fca5a5; }
    .turn-err { font-size: .8rem; align-self: flex-start; }
    .metrics { font-size: .72rem; color: #5d6b7d; align-self: flex-start; }
    .budget-ok { color: #4ade80; }
    .budget-over { color: #fbbf24; }
    .compose { display: flex; gap: .5rem; margin-top: 1rem; }
    input[type=text] {
      flex: 1; min-width: 0; font: inherit; padding: .65rem .9rem; border-radius: 999px;
      border: 1px solid var(--line); background: #0a111c; color: var(--ink);
    }
    #send {
      font: inherit; border: 0; border-radius: 999px; padding: .65rem 1.1rem; cursor: pointer;
      background: var(--accent); color: #fff; font-weight: 600;
    }
    #send:disabled { opacity: .4; cursor: default; }
    #summary { margin-top: .9rem; font-size: .78rem; color: #5d6b7d; text-align: center; }
    .hint { font-size: .8rem; color: #5d6b7d; text-align: center; margin: 0; line-height: 1.45; }
    footer { text-align: center; color: #4b5869; font-size: .78rem; }
    body.public .operator { display: none !important; }
  </style>
</head>
<body class="__BODY_CLASS__">
  <div class="shell">
    __BANNER__
    <header>
      <div class="brand" aria-hidden="true">__INITIAL__</div>
      <h1>__HEADING__</h1>
      <p class="sub">__SUBTITLE__</p>
    </header>
    <div class="card">
      <div class="stage">
        <button id="talk" disabled aria-label="Microphone">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
               stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <rect x="9" y="2" width="6" height="12" rx="3"></rect>
            <path d="M5 10v1a7 7 0 0 0 14 0v-1"></path><line x1="12" y1="18" x2="12" y2="22"></line>
          </svg>
        </button>
        <div id="talkLabel">Connecting…</div>
        <div id="state"><span class="dot"></span><span id="stateText">offline</span></div>
        <div class="controls">
          <button id="stop" class="ghost" disabled
                  title="Stop the agent talking (the mic stays on)">Stop speaking</button>
          <select id="mode" class="operator" title="How a pause mid-sentence is treated">
            <option value="continuation">Wait for me to finish</option>
            <option value="instant">Reply instantly</option>
          </select>
        </div>
        <p class="hint">Tap the mic once and just talk. It stays on for the whole call,
          and talking over the agent stops it. Headphones help.</p>
      </div>
      <div id="log"></div>
      <div class="compose">
        <input type="text" id="typed" placeholder="…or type a message" disabled />
        <button id="send" disabled>Send</button>
      </div>
      <div id="summary" class="operator">No turns yet.</div>
    </div>
    <footer>__FOOTER__</footer>
  </div>
<script>
const CONFIG = __CONFIG__;
const WS_SCHEME = location.protocol === "https:" ? "wss://" : "ws://";
const WS_URL = WS_SCHEME + location.host + "/voice/live";

const els = {
  talk: document.getElementById("talk"),
  talkLabel: document.getElementById("talkLabel"),
  stop: document.getElementById("stop"),
  dot: document.querySelector("#state .dot"),
  stateText: document.getElementById("stateText"),
  log: document.getElementById("log"),
  summary: document.getElementById("summary"),
  typed: document.getElementById("typed"),
  send: document.getElementById("send"),
  mode: document.getElementById("mode"),
};

let socket = null;
let ready = null;
let holding = false;
let currentTurn = 0;
let turnNodes = {};
const firstAudioSamples = [];

// --- playback -------------------------------------------------------------
// One AudioContext for output, at the rate the handshake declared. Chunks are
// scheduled back to back against a moving playhead rather than played on
// arrival, or every network jitter becomes an audible gap.
let outCtx = null;
let playhead = 0;

function stopPlayback() {
  if (outCtx) { outCtx.close(); outCtx = null; }
  playhead = 0;
}

function playPcm(buffer) {
  if (!outCtx) {
    outCtx = new AudioContext({ sampleRate: ready.sample_rate_out });
    playhead = outCtx.currentTime;
  }
  // Defensive: `new Int16Array` throws on an odd byte length, which would
  // kill this frame inside onmessage. The server keeps the stream
  // sample-aligned (app/voice/session.py::_speak) — this is the second line
  // of that defence, not a substitute for it.
  const usable = buffer.byteLength - (buffer.byteLength % 2);
  if (!usable) return;
  const pcm = new Int16Array(buffer, 0, usable / 2);
  if (!pcm.length) return;
  const audio = outCtx.createBuffer(1, pcm.length, ready.sample_rate_out);
  const channel = audio.getChannelData(0);
  for (let i = 0; i < pcm.length; i++) channel[i] = pcm[i] / 32768;
  const source = outCtx.createBufferSource();
  source.buffer = audio;
  source.connect(outCtx.destination);
  const at = Math.max(outCtx.currentTime, playhead);
  source.start(at);
  playhead = at + audio.duration;
}

// --- capture --------------------------------------------------------------
// The worklet lives in a Blob so this page stays a single file. It emits
// frame-sized Int16 buffers; the resampling to 16kHz is the AudioContext's.
const WORKLET = `
class PcmCapture extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.frame = options.processorOptions.frameSamples;
    this.buffer = new Int16Array(this.frame);
    this.filled = 0;
  }
  process(inputs) {
    const input = inputs[0][0];
    if (!input) return true;
    for (let i = 0; i < input.length; i++) {
      const clamped = Math.max(-1, Math.min(1, input[i]));
      this.buffer[this.filled++] = clamped < 0 ? clamped * 32768 : clamped * 32767;
      if (this.filled === this.frame) {
        const out = this.buffer.slice();
        this.port.postMessage(out.buffer, [out.buffer]);
        this.filled = 0;
      }
    }
    return true;
  }
}
registerProcessor("pcm-capture", PcmCapture);
`;

let inCtx = null;
let micNode = null;

async function startMic() {
  if (micNode) return;
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
  });
  inCtx = new AudioContext({ sampleRate: ready.sample_rate_in });
  const url = URL.createObjectURL(new Blob([WORKLET], { type: "application/javascript" }));
  await inCtx.audioWorklet.addModule(url);
  URL.revokeObjectURL(url);
  const frameSamples = Math.round(ready.sample_rate_in * ready.frame_ms / 1000);
  micNode = new AudioWorkletNode(inCtx, "pcm-capture", {
    processorOptions: { frameSamples },
  });
  micNode.port.onmessage = (event) => {
    if (holding && socket && socket.readyState === WebSocket.OPEN) socket.send(event.data);
  };
  inCtx.createMediaStreamSource(stream).connect(micNode);
  // A zero-gain sink: some browsers stop pulling from a worklet that isn't
  // connected to anything, which silently produces no frames at all.
  const sink = inCtx.createGain();
  sink.gain.value = 0;
  micNode.connect(sink).connect(inCtx.destination);
}

// --- transcript ----------------------------------------------------------
function turnNode(turn) {
  if (!turnNodes[turn]) {
    const wrap = document.createElement("div");
    wrap.className = "turn";
    wrap.innerHTML =
      '<div class="said"></div><div class="tools"></div><div class="reply"></div>' +
      '<div class="turn-err"></div><div class="metrics"></div>';
    els.log.appendChild(wrap);
    turnNodes[turn] = wrap;
  }
  return turnNodes[turn];
}

// Follow the conversation as it grows — but only while the reader is already
// at (or near) the bottom, so scrolling up to reread something isn't yanked
// back down by the next token.
let stickToBottom = true;
els.log.addEventListener("scroll", () => {
  stickToBottom = els.log.scrollHeight - els.log.scrollTop - els.log.clientHeight < 48;
});
function followLog() {
  if (stickToBottom) els.log.scrollTop = els.log.scrollHeight;
}

const STATE_TEXT = {
  idle: "Ready", listening: "Listening…", thinking: "Thinking…", speaking: "Speaking…",
};

function setState(value) {
  els.dot.className = "dot " + value;
  els.stateText.textContent = STATE_TEXT[value] || value;
  document.body.classList.remove("idle", "listening", "thinking", "speaking");
  document.body.classList.add(value);
  els.stop.disabled = (value === "idle");
}

function renderSummary() {
  if (!firstAudioSamples.length) return;
  const sorted = [...firstAudioSamples].sort((a, b) => a - b);
  const at = (f) => sorted[Math.max(0, Math.ceil(f * sorted.length) - 1)];
  const p50 = Math.round(at(0.5)), p95 = Math.round(at(0.95));
  const verdict = p50 <= 800 ? "inside" : "over";
  els.summary.innerHTML =
    `<strong>${sorted.length} turn(s)</strong> · end-of-speech to first audio — ` +
    `p50 <strong>${p50}ms</strong>, p95 <strong>${p95}ms</strong> · ` +
    `<span class="${p50 <= 800 ? "budget-ok" : "budget-over"}">` +
    `${verdict} the 600-800ms budget</span>`;
}

const ms = (value) => (value == null ? "-" : Math.round(value) + "ms");
const inBudget = (value) => value != null && value <= 800;

function handle(message) {
  handleMessage(message);
  followLog();
}

const esc = (value) => String(value ?? "").replace(/[&<>"]/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

// A tool-call row (ui.show_tool_calls): display only, never spoken. The
// server already reduced it to a name, where it ran and how it went.
function toolRow(message) {
  const box = turnNode(message.turn).querySelector(".tools");
  if (message.phase === "start") {
    const row = document.createElement("div");
    row.className = "tool running";
    row.dataset.name = message.name;
    const label = message.detail || message.name;
    const via = (message.detail ? message.name + " · " : "") + message.via;
    row.innerHTML = '<span class="ti"></span><code>' + esc(label) + "</code>" +
      '<span class="via">' + esc(via) + '</span><span class="ms"></span>';
    box.appendChild(row);
    return;
  }
  const row = [...box.querySelectorAll(".tool.running")].find(
    (r) => r.dataset.name === message.name);
  if (!row) return;
  row.className = "tool " + (message.ok === false ? "error" : "ok");
  row.querySelector(".ti").textContent = message.ok === false ? "✕" : "✓";
  if (message.ms != null) {
    row.querySelector(".ms").textContent = (message.ms / 1000).toFixed(1) + "s";
  }
}

function handleMessage(message) {
  switch (message.type) {
    case "tool":
      toolRow(message);
      break;
    case "ready":
      ready = message;
      els.talk.disabled = false;
      els.talkLabel.textContent = "Tap to talk";
      els.typed.disabled = false;
      els.send.disabled = false;
      if (message.utterance_mode) els.mode.value = message.utterance_mode;
      els.summary.textContent =
        `Connected to ${message.tenant_name}` +
        ` · stt: ${message.stt_provider} · tts: ${message.tts_provider}`;
      // The public page opens with the bot's own greeting, like a call
      // would; the operator tester keeps its log for real turns only.
      if (CONFIG.public && CONFIG.greeting && !turnNodes[0]) {
        turnNode(0).querySelector(".reply").textContent = CONFIG.greeting;
      }
      setState("idle");
      break;
    case "state":
      // Binary frames carry no turn of their own and inherit this one, which
      // is why `state` always precedes a turn's first audio frame.
      if (message.turn !== currentTurn) { currentTurn = message.turn; stopPlayback(); }
      setState(message.state);
      break;
    case "transcript": {
      const node = turnNode(message.turn);
      const said = node.querySelector(".said");
      // Finals accumulate; only the trailing interim is replaced. A pause
      // mid-sentence produces two finals for one question, and overwriting
      // made the first half disappear from the screen while the bot had
      // heard all of it — which read as the bot losing track.
      if (message.final) {
        said.dataset.final = ((said.dataset.final || "") + " " + message.text).trim();
      }
      const tail = message.final ? "" : " " + message.text;
      said.textContent = ((said.dataset.final || "") + tail).trim();
      said.className = "said" + (message.final ? "" : " interim");
      break;
    }
    case "token": {
      const reply = turnNode(message.turn).querySelector(".reply");
      reply.textContent = (reply.textContent || "") + message.text;
      break;
    }
    case "metrics": {
      const node = turnNode(message.turn).querySelector(".metrics");
      const first = message.first_audio_ms;
      if (first != null) { firstAudioSamples.push(first); renderSummary(); }
      node.innerHTML =
        (message.interrupted
          ? '<span class="err">interrupted — the answer was still coming</span> · '
          : "") +
        `first audio <span class="${inBudget(first) ? "budget-ok" : "budget-over"}">` +
        `${first == null ? "none" : ms(first)}</span>` +
        ` · first token ${ms(message.first_token_ms)}` +
        ` · transcript ${ms(message.stt_final_ms)}` +
        ` · total ${ms(message.total_ms)}`;
      break;
    }
    case "error": {
      // Its own line, not the metrics line. They shared one, and metrics
      // always arrive last — so a turn that died mid-answer overwrote its
      // own explanation and looked like a bot that simply stopped talking.
      const node = turnNode(message.turn || currentTurn).querySelector(".turn-err");
      node.innerHTML = '<span class="err">' + message.message + "</span>";
      break;
    }
    case "closing":
      els.summary.innerHTML += `<br><span class="err">closed: ${message.reason}</span>`;
      els.talkLabel.textContent = "Call ended. Reload to start again.";
      els.talk.disabled = true;
      els.typed.disabled = true;
      els.send.disabled = true;
      setState("idle");
      break;
  }
}

function connect() {
  socket = new WebSocket(WS_URL);
  socket.binaryType = "arraybuffer";
  socket.onopen = () => socket.send(JSON.stringify({ type: "auth", token: CONFIG.token }));
  socket.onmessage = (event) => {
    if (typeof event.data === "string") handle(JSON.parse(event.data));
    else if (ready) playPcm(event.data);
  };
  socket.onclose = () => {
    setState("idle");
    els.talk.disabled = true;
    els.talkLabel.textContent = "Disconnected. Reload to reconnect.";
    els.typed.disabled = true;
    els.send.disabled = true;
    stopPlayback();
  };
}

function send(payload) {
  if (socket && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(payload));
}

// A mic switch, not a talk button. On means on: it stays open across the
// whole conversation, and the server's speech recognition decides where each
// sentence ends (Deepgram's own endpointing) rather than making the listener
// announce it. Nothing here times anything or measures silence — a browser
// guessing at that would be a second, worse opinion about the same audio.
async function micOn() {
  try {
    await startMic();
  } catch (err) {
    els.talkLabel.textContent = "Microphone blocked. Allow it in the address bar.";
    els.summary.innerHTML = '<span class="err">microphone blocked: ' + err + "</span>";
    return;
  }
  if (inCtx && inCtx.state === "suspended") await inCtx.resume();
  holding = true;
  els.talk.classList.add("live");
  els.talkLabel.textContent = "Mic on. Tap to mute.";
  send({ type: "mic_on" });
}

function micOff() {
  if (!holding) return;
  holding = false;
  els.talk.classList.remove("live");
  els.talkLabel.textContent = "Tap to talk";
  send({ type: "mic_off" });
}

els.talk.addEventListener("click", () => {
  if (holding) micOff();
  else micOn();
});
// Space toggles it too — but never while typing in the text box, where a
// space is just a space.
document.addEventListener("keydown", (event) => {
  if (event.code === "Space" && event.target !== els.typed && !els.talk.disabled) {
    event.preventDefault();
    if (holding) micOff();
    else micOn();
  }
});
els.stop.addEventListener("click", () => { stopPlayback(); send({ type: "cancel" }); });
els.mode.addEventListener("change", () => send({ type: "mode", value: els.mode.value }));
els.send.addEventListener("click", () => {
  const text = els.typed.value.trim();
  if (!text) return;
  els.typed.value = "";
  stopPlayback();
  send({ type: "text", text });
});
els.typed.addEventListener("keydown", (event) => {
  if (event.key === "Enter") els.send.click();
});

connect();
</script>
</body>
</html>
"""


def render_voice_tester_page(tenant_name: str, token: str, *, variant: str) -> str:
    """The operator's Test Voice page — the voice equivalent of
    `_test_agent_page`, with latency metrics and the pause-mode switch.

    Keeps the draft/live accent the chat tester uses — amber still reads as
    "unpublished" against black, and losing that signal on a second surface
    would be worse than any styling win.
    """
    is_draft = variant == "draft"
    banner = (
        "Voice draft preview: you're talking to the unpublished draft. It's re-read on "
        "every turn, so further edits show up live in this tab."
        if is_draft
        else "Private test link: signed, not discoverable, and it expires on its own. "
        "Latency is measured from the end of your speech to the agent's first audio."
    )
    return _render(
        tenant_name,
        token,
        variant=variant,
        public=False,
        subtitle="Voice tester",
        banner=banner,
        banner_class="banner draft" if is_draft else "banner",
        accent="#d97706" if is_draft else "#2563eb",
        footer="Operator view · per-turn latency is shown under each reply",
    )


def render_public_voice_page(
    tenant_name: str, token: str, *, greeting: str, accent: str | None = None
) -> str:
    """The customer-facing "Share voice agent" page (`/bot/{key}/voice`).

    No operator framing at all — no metrics, no pause-mode switch, no
    provider names: just the business, a microphone, and the conversation.
    The token is minted fresh per page load (app/main.py), so the page URL is
    permanent while the credential inside it is short-lived.
    """
    return _render(
        tenant_name,
        token,
        variant="live",
        public=True,
        subtitle="Talk to us. Tap the microphone and speak.",
        banner="",
        accent=accent or "#2563eb",
        footer="Voice assistant · your conversation isn't recorded on this page",
        greeting=greeting,
    )


def _render(
    tenant_name: str,
    token: str,
    *,
    variant: str,
    public: bool,
    subtitle: str,
    banner: str,
    accent: str,
    footer: str,
    greeting: str = "",
    banner_class: str = "banner",
) -> str:
    initial = next((ch for ch in tenant_name if ch.isalnum()), "?").upper()
    banner_html = f'<div class="{banner_class}">{html.escape(banner)}</div>' if banner else ""
    return (
        _PAGE.replace("__TITLE__", html.escape(tenant_name))
        .replace("__BODY_CLASS__", "public idle" if public else "idle")
        .replace("__BANNER__", banner_html)
        .replace("__INITIAL__", html.escape(initial))
        .replace("__HEADING__", html.escape(tenant_name))
        .replace("__SUBTITLE__", html.escape(subtitle))
        .replace("__FOOTER__", html.escape(footer))
        # A colour goes into CSS, so only a strict hex value is accepted —
        # anything else would be a style-injection seam.
        .replace("__ACCENT__", accent if _HEX.fullmatch(accent) else "#2563eb")
        # `json.dumps`, never string interpolation: the token goes into a
        # JS literal, and quoting it by hand is how an XSS gets written.
        # `</` is escaped too, so no value can close the <script> tag.
        .replace(
            "__CONFIG__",
            json.dumps(
                {"token": token, "variant": variant, "public": public, "greeting": greeting}
            ).replace("</", "<\\/"),
        )
    )


_HEX = re.compile(r"#[0-9a-fA-F]{3,8}")
