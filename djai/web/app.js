// djai web ui - polls /status.json and applies live config via POST /config.

"use strict";

const $ = (id) => document.getElementById(id);
const POLL_MS = 2000;
let lastStatus = null;

// status field -> form input id (inputs are only refreshed when not focused)
const FIELDS = {
  station: "f-station",
  persona: "f-persona",
  vibe: "f-vibe",
  brain_provider: "f-provider",
  brain_base_url: "f-brain-url",
  model: "f-model",
  tts: "f-tts",
  talk_every: "f-talk",
  deslop: "f-deslop",
  duck_gain: "f-duck",
  fade_beats: "f-fade",
  elevenlabs_voice: "f-el-voice",
  elevenlabs_model: "f-el-model",
  openai_voice: "f-oa-voice",
  openai_model: "f-oa-model",
  openai_base_url: "f-oa-url",
  groq_voice: "f-gq-voice",
  groq_model: "f-gq-model",
  piper_voice: "f-piper",
  tts_command: "f-cmd",
};

// key name -> status-note id; the inputs themselves always stay blank
const KEYS = {
  anthropic: "s-anthropic",
  elevenlabs: "s-elevenlabs",
  openai: "s-openai",
  groq: "s-groq",
  google: "s-google",
  xai: "s-xai",
  mistral: "s-mistral",
};

const KEY_INPUTS = ["k-anthropic", "k-elevenlabs", "k-openai", "k-groq",
                    "k-google", "k-xai", "k-mistral"];

function fmtClock(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  const h = String(Math.floor(s / 3600)).padStart(2, "0");
  const m = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
  return `${h}:${m}:${String(s % 60).padStart(2, "0")}`;
}

function render(s) {
  document.title = s.station;
  $("station").textContent = s.station;

  $("now").textContent = s.current ? s.current.name : "silence…";
  $("nowmeta").textContent = s.current
    ? `${s.current.bpm} BPM · ${s.current.key || "?"}`
    : "";

  const hist = $("hist");
  hist.replaceChildren();
  if (!s.history.length) {
    const li = document.createElement("li");
    li.className = "dim";
    li.textContent = "nothing yet";
    hist.append(li);
  }
  for (const t of s.history) {
    const li = document.createElement("li");
    li.textContent = `${t.name} (${t.bpm} BPM)`;
    hist.append(li);
  }

  for (const [key, id] of Object.entries(FIELDS)) {
    const el = $(id);
    if (document.activeElement !== el) el.value = s[key] ?? "";
  }
  for (const [key, noteId] of Object.entries(KEYS)) {
    $(noteId).textContent = s.keys[key] ? `(set: ${s.keys[key]})` : "(not set)";
  }
  $("duckval").textContent = `${Math.round(s.duck_gain * 100)}%`;

  const brain = s.brain_active || (s.brain_provider === "auto" ? "none" : s.brain_provider);
  $("vibenote").textContent = s.llm_selector
    ? `(${brain} is picking)`
    : "(BPM autopilot)";
  $("brainnote").textContent = s.brain_active
    ? `(active: ${s.brain_active})`
    : "(no key, heuristics)";

  $("btn-pause").textContent = s.paused ? "▶" : "⏸"; // play / pause glyph
  $("btn-pause").classList.toggle("active", !!s.paused);
  $("now").classList.toggle("paused", !!s.paused);
  $("ttsnote").textContent = s.voice
    ? (s.tts_active ? `(on air via ${s.tts_active})` : "")
    : "(voice off, pick an engine to enable)";

  const stream = s.stream_url ? ` · ${s.stream_url.replace(/:[^:@/]*@/, ":•••@")}` : "";
  $("foot").textContent =
    `${s.mode}${stream} · up ${fmtClock(s.uptime)}` +
    (s.config_path ? ` · config: ${s.config_path}` : "");
}

function tickElapsed() {
  const c = lastStatus && lastStatus.current;
  $("elapsed").textContent = c ? fmtClock(Date.now() / 1000 - c.started) : "";
}

async function poll() {
  try {
    const res = await fetch("/status.json");
    lastStatus = await res.json();
    $("live-dot").style.visibility = "visible";
    render(lastStatus);
  } catch {
    $("live-dot").style.visibility = "hidden"; // station process is gone
  }
}

$("f-duck").addEventListener("input", (ev) => {
  $("duckval").textContent = `${Math.round(ev.target.value * 100)}%`;
});

// Transport controls POST /control (separate from the config form).
for (const btn of document.querySelectorAll(".transport-btn")) {
  btn.addEventListener("click", async () => {
    try {
      await fetch("/control", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ action: btn.dataset.action }),
      });
      poll();
    } catch {
      /* station gone; the live dot already reflects it */
    }
  });
}

$("cfg").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const body = new URLSearchParams(new FormData(ev.target, ev.submitter));
  await fetch("/config", {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body,
  });
  for (const id of KEY_INPUTS) {
    $(id).value = ""; // never keep secrets sitting in the DOM
  }
  await poll();
  $("applied").textContent = lastStatus?.notice || "applied";
  setTimeout(() => ($("applied").textContent = ""), 4000);
});

poll();
setInterval(poll, POLL_MS);
setInterval(tickElapsed, 1000);
