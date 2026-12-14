// The station's page: shows what the server plans and writes, and plays it.
import {StationPlayer} from "/radio-player.js";
import {language, t} from "/radio-text.js";

const $ = id => document.getElementById(id);
const FORM = "ace-radio-form", LEVEL = "ace-radio-volume";
const KEYS = ["C", "G", "D", "A", "E", "B", "F#", "D♭", "A♭", "E♭", "B♭", "F"].map(note => `${note} major`)
  .concat(["A", "E", "B", "F#", "C#", "G#", "E♭", "B♭", "F", "C", "G", "D"].map(note => `${note} minor`));
const EXAMPLE = {
  start: {caption: "Ambient electronica, warm analog pads, felt piano and soft sub bass. Calm, nocturnal, wide and spacious mix.", bpm: "72", keyscale: "D minor"},
  end: {caption: "Melodic techno with arpeggiated synths, driving kick, rumbling bass and metallic percussion. Energetic, hypnotic, polished club mix.", bpm: "122", keyscale: "A minor"},
};
const me = Math.random().toString(36).slice(2);
let state = {on_air: false}, models = [], failure = "";

async function api(path, body) {
  const response = await fetch(`/api/radio${path}`, body && {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
  });
  if (response.ok) return response;
  const reply = await response.json().catch(() => ({}));
  throw new Error(reply.error ?? response.statusText);
}

const player = new StationPlayer({
  read: async (index, start, end) => (await api(`/pcm?index=${index}&start=${start}&end=${end}`)).arrayBuffer(),
  onChange: error => {
    if (error) failure = error.message;
    const index = player.lead?.song.index;
    // A new song is reported at once; the position goes with the next round.
    if (index !== undefined && index !== state.current && player.playing) round();
    showPlaying();
  },
});

// Form

for (const name of ["start", "end"]) $(`${name}-end`).append($("prompt").content.cloneNode(true));
document.documentElement.lang = language;
for (const node of document.querySelectorAll("[data-t]")) node.textContent = t(node.dataset.t);
for (const node of document.querySelectorAll("[data-tip]")) node.title = t(node.dataset.tip);
$("keys").replaceChildren(...KEYS.map(key => Object.assign(document.createElement("option"), {value: key})));
const form = $("editor"), part = (end, name) => $(`${end}-end`).querySelector(`[data-name="${name}"], [data-field="${name}"]`);
const FIELDS = ["genre", "instruments", "mood", "production"];
const touched = {start: false, end: false};  // Whether the listener corrected the parts.

function readPrompt(end) {
  const values = Object.fromEntries(["caption", "theme", "lyrics", "bpm", "keyscale", "timesignature"].map(name => [name, part(end, name).value.trim()]));
  if (touched[end]) values.fields = Object.fromEntries(FIELDS.map(name => [name, part(end, name).value]));
  return values;
}
function readForm() {
  const choice = name => form.elements[name].value;
  return {
    start: readPrompt("start"), end: readPrompt("end"), vocals: choice("vocals"), language: choice("language"), provider: choice("provider"),
    model: choice("model"), curve: choice("curve"), minutes: choice("minutes"), shortest: choice("shortest"), longest: choice("longest"), loop: choice("loop"), crossfade: choice("crossfade"), seed: choice("seed"), sequence: choice("sequence").trim(),
  };
}
function fillForm(values) {
  for (const end of ["start", "end"]) for (const [name, value] of Object.entries(values[end] ?? {})) {
    if (name !== "fields") part(end, name).value = value;
    else { touched[end] = true; for (const field of FIELDS) part(end, field).value = value[field] ?? ""; }
  }
  for (const [name, value] of Object.entries(values)) if (form.elements[name] && typeof value === "string") form.elements[name].value = value;
}
function showForm() {
  const sung = form.elements.vocals.value === "always", provider = form.elements.provider.value;
  $("language-field").hidden = !sung || provider === "none";
  for (const field of form.querySelectorAll(".lyrics")) field.hidden = !sung;
  // Only a language model can write about a theme.
  for (const field of form.querySelectorAll(".theme")) field.hidden = !sung || provider === "none";
  $("end-end").disabled = form.elements.loop.value === "drift";
  // A sequence takes the place of the keys of both ends.
  for (const end of ["start", "end"]) part(end, "keyscale").disabled = Boolean(form.elements.sequence.value.trim());
  const server = models.find(entry => entry.id === provider);
  $("model-field").hidden = !server?.models.length;
  const model = server?.models.find(entry => entry.name === form.elements.model.value);
  $("writer-hint").textContent = provider === "none" ? t("hint-own")
    : server && !server.models.length ? t("unreachable", {name: provider}) : model?.place ? t(`hint-${model.place}`) : "";
}
function showModels(chosen) {
  const server = models.find(entry => entry.id === form.elements.provider.value);
  form.elements.model.replaceChildren(...(server?.models ?? []).map(({name}) => new Option(name, name, false, name === chosen)));
  showForm();
}
async function loadModels() {
  const saved = form.elements.model.dataset.saved;
  const reply = await (await api("/models")).json();
  models = reply.providers;
  const [provider, ...model] = reply.chosen.split(":");
  if (!saved && provider !== "none" && form.elements.provider.value === "none") form.elements.provider.value = provider;
  showModels(saved || model.join(":"));
}
function station(values) {
  return {
    start: values.start, end: values.loop === "drift" ? null : values.end, vocals: values.vocals, language: values.language,
    total_minutes: values.minutes, segment_seconds: [values.shortest, values.longest].sort((a, b) => a - b), curve: values.curve, loop: values.loop, keys: values.sequence, crossfade_seconds: values.crossfade,
    seed: values.seed === "" ? Math.floor(Math.random() * 2 ** 31) : values.seed,
  };
}

form.addEventListener("input", event => {
  const end = event.target.closest("#start-end") ? "start" : "end";
  if (event.target.dataset.field) touched[end] = true;
  if (event.target.dataset.name === "caption") touched[end] = false;
});
form.addEventListener("change", event => {
  if (event.target.name === "provider") showModels();
  showForm();
  localStorage.setItem(FORM, JSON.stringify(readForm()));
});
for (const end of ["start", "end"]) $(`${end}-end`).querySelector("details").addEventListener("toggle", async event => {
  if (!event.target.open || touched[end]) return;
  const fields = await (await api("/fields", {caption: part(end, "caption").value})).json();
  for (const name of FIELDS) part(end, name).value = [fields[name]].flat().join(", ");
});
function explain(message) {
  const key = message.match(/Unknown key: (.*)\. Write it like/)?.[1];
  return key ? t("unknown-key", {key}) : t(message);
}
async function act(work) {
  $("problem").textContent = "";
  try { await work(); } catch (error) { $("problem").textContent = explain(error.message); }
}
form.addEventListener("submit", event => {
  event.preventDefault();
  act(async () => {
    const values = readForm();
    localStorage.setItem(FORM, JSON.stringify(values));
    const writer = values.provider === "none" || !values.model ? "none" : `${values.provider}:${values.model}`;
    player.stop();
    failure = "";
    // Opening the sound here, inside the click, lets the first song start by itself.
    const sound = player.initialize();
    show(await (await api("/start", {station: station(values), writer})).json());
    await sound;
    await play();
    scrollTo({top: 0, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
  });
});
$("redirect").onclick = () => act(async () => {
  if (!form.reportValidity()) return;
  const values = readForm();
  show(await (await api("/destination", {end: values.end, curve: values.curve, keys: values.sequence})).json());
});
$("off").onclick = () => act(async () => { player.stop(); show(await (await api("/stop", {})).json()); });

// The models are only stopped by a second press, within a few seconds of the first.
let armed = 0;
function arm(on) {
  clearTimeout(armed);
  armed = on ? setTimeout(() => { arm(false); $("problem").textContent = ""; }, 6000) : 0;
  $("models").textContent = t(on ? "models-sure" : "models-off");
}
arm(false);
$("models").onclick = () => {
  if (!armed) {
    arm(true);
    $("problem").textContent = t(state.on_air ? "models-warning" : "models-tip");
    return;
  }
  arm(false);
  act(async () => {
    const reply = await (await api("/stop-models", {})).json();
    player.stop();
    show(reply);
  });
};

// Controls

async function play() {
  show(await (await api("/position", {player: me, claim: true})).json());
  await player.play();
}
const song = () => state.segments?.[player.lead?.song.index ?? state.current];
$("play").onclick = () => act(() => player.playing ? player.pause() : play());
$("skip").onclick = () => { player.skip(); showPlaying(); };
$("freeze").onclick = () => act(async () => show(await (await api("/freeze", {frozen: !state.frozen})).json()));
$("like").onclick = () => act(async () => show(await (await api("/like", {index: song().index})).json()));
$("save").onclick = () => act(async () => show(await (await api("/save", {index: song().index})).json()));
$("export").onclick = () => act(async () => show(await (await api("/export", {})).json()));
$("volume").oninput = event => { player.setVolume(event.target.value ** 2); localStorage.setItem(LEVEL, event.target.value); };

// What is on the air

const SVG = "http://www.w3.org/2000/svg";
function drawn(name, attributes, text) {
  const node = document.createElementNS(SVG, name);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  return node;
}
let dialKey = "";
function showDial() {
  const dial = $("dial"), width = dial.clientWidth, legs = state.legs ?? [];
  const current = player.lead?.song.index ?? Math.max(0, state.current ?? 0);
  // The journey being travelled; the plan of the next one is only a few songs.
  const leg = legs.findLast(entry => entry.first <= current) ?? legs[0];
  const last = leg && legs.filter(entry => entry.first === leg.first).at(-1);
  const first = last?.first ?? 0;
  const frozen = state.frozen || state.segments?.some(segment => segment.frozen && segment.index >= first);
  const count = Math.max(last?.count ?? 12, frozen ? (state.segments.length - first) : 0);
  const step = width / count, lampTop = 50, lampHeight = 12;
  const value = (list, i) => state.segments?.[first + i]?.[list] ?? last?.[list]?.[i];
  const key = JSON.stringify([width, first, count, last?.bpm, last?.keyscale, state.segments?.slice(first).map(s => [s.status, s.bpm, s.keyscale])]);
  if (key !== dialKey) {
    dialKey = key;
    const nodes = [drawn("defs", {})];
    nodes[0].innerHTML = '<pattern id="writing" width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="3.5" height="7" fill="#a87845"/></pattern>';
    const every = Math.ceil(64 / step);
    const names = Array.from({length: count}, (_, i) => value("keyscale", i));
    // Where the keys change too often for their names, they are written short: "Am" for "A minor".
    const changes = names.flatMap((name, i) => name && name !== names[i - 1] ? [i] : []);
    const short = changes.some((at, i) => i && (at - changes[i - 1]) * step < 84), room = short ? 36 : 84;
    let shown = "", free = 0;
    for (let i = 0; i < count; i++) {
      const x = i * step, centre = x + step / 2, segment = state.segments?.[first + i];
      for (let j = 0; j < 4; j++) if ((j || i % every) && !(i === count - 1 && j > 1)) nodes.push(drawn("line", {class: "tick", x1: centre + j * step / 4, x2: centre + j * step / 4, y1: j ? 34 : 29, y2: 42}));
      if (i % every === 0) nodes.push(drawn("line", {class: "mark", x1: centre, x2: centre, y1: 24, y2: 42}));
      const bpm = value("bpm", i);
      if (i % every === 0 && bpm) nodes.push(drawn("text", {x: centre, y: 15}, bpm));
      nodes.push(drawn("rect", {class: `lamp ${segment?.status ?? ""}`, x: x + 2, y: lampTop, width: Math.max(1, step - 4), height: lampHeight, rx: 1.5}));
      const name = names[i];
      if (name && name !== shown && centre >= free) {
        nodes.push(drawn("text", {class: "key", x: Math.min(width - room * .4, Math.max(room * .4, centre)), y: 84}, short ? name.replace(" minor", "m").replace(" major", "") : name));
        shown = name; free = centre + room;
      }
    }
    nodes.push(drawn("line", {class: "needle", x1: 0, x2: 0, y1: 4, y2: lampTop + lampHeight + 6}));
    dial.replaceChildren(...nodes);
    dial.setAttribute("viewBox", `0 0 ${width} 104`);
  }
  const playing = song(), length = playing && (playing.leave ?? playing.duration);
  const done = playing ? Math.min(1, (player.lead?.position ?? state.position ?? 0) / length) : 0;
  const needle = dial.querySelector(".needle");
  needle.style.display = state.on_air ? "" : "none";
  needle.style.transform = `translateX(${(Math.max(0, current - first) + done) * step}px)`;
  dial.setAttribute("aria-label", state.on_air ? t("dial", {index: current - first + 1, count}) : t("idle"));
}

function notice() {
  if (failure) return t(failure);
  if (!state.on_air) return state.readiness === undefined ? "" : state.readiness === null ? t("no-service") : state.readiness === "ready" ? "" : t(state.readiness === "stopping" ? "models-stopping" : "warming");
  if (state.service_error) return /Connection refused|unreachable/i.test(state.service_error) ? t("no-service") : /warming|Load the resident/.test(state.service_error) ? t("warming") : state.service_error;
  if (player.skipping) return t("skipping");
  if (state.current < 0 && !state.segments.some(s => s.playable)) return t(state.writing && !state.segments[0].session_id ? "first-words" : "first");
  if (player.playing && player.waiting) {
    if (player.lead?.state === "ended" && state.finished) return t("finished");
    if (player.lead?.state !== "playing" && player.lead?.position > 1) return t("waiting");
  }
  if (!player.playing && state.current < 0) return t("ready");
  if (state.frozen) return t("frozen");
  const [warning] = state.warnings ?? [];
  return warning ? t(warning.code, warning) : "";
}

function showPlaying() {
  const now = song(), on = state.on_air;
  $("song").textContent = on ? now?.fields.genre ?? state.segments[0]?.fields.genre : t("idle");
  $("caption").textContent = on ? (now ?? state.segments[0])?.caption.split(" Opens with a sparse intro")[0] : t("idle-text");
  $("bpm").textContent = now?.bpm ?? "–";
  $("keyscale").textContent = now?.keyscale ?? "–";
  $("travelled").textContent = now ? `${Math.round(now.t * 100)} %` : "–";
  $("play").setAttribute("aria-pressed", player.playing);
  $("play").setAttribute("aria-label", t(player.playing ? "pause" : "play"));
  $("play-label").textContent = t(player.playing ? "pause" : "play");
  $("play").disabled = !on;
  $("skip").disabled = !player.playing || player.skipping;
  $("freeze").disabled = !on;
  $("freeze").setAttribute("aria-pressed", Boolean(state.frozen));
  $("like").disabled = !now;
  $("save").disabled = !now?.complete || now.saved;
  $("save").textContent = t(now?.saved ? "saved" : "save");
  $("export").disabled = !state.segments?.[0]?.complete || state.export?.status === "working";
  const text = notice();
  if ($("notice").textContent !== text) $("notice").textContent = text;
  showDial();
}
let exportKey = "";
function showExport() {
  const key = JSON.stringify(state.export ?? null);
  if (key === exportKey) return;
  exportKey = key;
  const {status, done, total, path, error} = state.export ?? {};
  $("exported").replaceChildren(...!status ? [] : status === "working" ? [t("exporting", {done, total})]
    : status === "failed" ? [t("export-failed", {message: error})]
    : [t("exported", {path}), ...["flac", "cue", "json"].map(kind =>
      Object.assign(document.createElement("a"), {href: `/api/radio/set?kind=${kind}`, textContent: kind.toUpperCase()}))]);
}

// Sections of a song's words: the tag that opens each one, without brackets, and its lines.
const sections = lyrics => lyrics.split(/\n(?=\s*\[)/).map(part => {
  const [, tag = "", lines] = part.trim().match(/^(?:\[([^\]]*)\])?\s*([^]*)$/);
  return {tag, lines};
}).filter(({lines}) => lines);
let wordsKey = "";
function showWords() {
  const now = state.on_air ? song() ?? state.segments[0] : null;
  const key = now?.sung ? now.lyrics : "";
  if (key === wordsKey) return;
  wordsKey = key;
  $("words").hidden = !key;
  $("words-text").replaceChildren(...sections(key).map(({tag, lines}) => {
    const part = document.createElement("p"), name = document.createElement("span");
    name.textContent = tag && `${tag}\n`;
    part.append(name, lines);
    return part;
  }));
}

// The words of a song that is still to come. While they are edited the radio holds that song back.
const lyricsForm = $("lyrics-editor"), lyricsBox = lyricsForm.elements.lyrics;
let opened = null;
async function openLyrics(segment) {
  if (opened?.editable) await closeLyrics();
  opened = segment;
  $("lyrics-problem").textContent = "";
  if (segment.editable) {
    try { await api("/edit", {index: segment.index, open: true}); }
    catch (error) { opened = {...segment, editable: false}; $("lyrics-problem").textContent = t(error.message); }
  }
  $("lyrics-title").textContent = t("lyrics-of", {number: segment.index + 1, genre: segment.fields.genre});
  $("lyrics-hint").textContent = t(opened.editable ? "lyrics-hint" : "lyrics-fixed");
  lyricsBox.value = segment.lyrics;
  lyricsBox.readOnly = !opened.editable;
  $("lyrics-save").hidden = !opened.editable;
  lyricsForm.hidden = false;
  lyricsBox.focus();
}
async function closeLyrics() {
  const {index, editable} = opened ?? {};
  opened = null;
  lyricsForm.hidden = true;
  if (editable && state.on_air) await api("/edit", {index, open: false}).catch(() => {});
}
$("lyrics-close").onclick = closeLyrics;
lyricsForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (!opened?.editable) return;
  $("lyrics-problem").textContent = "";
  try {
    const reply = await (await api("/lyrics", {index: opened.index, lyrics: lyricsBox.value})).json();
    opened = null;
    lyricsForm.hidden = true;
    show(reply);
  } catch (error) { $("lyrics-problem").textContent = t(error.message); }
});

let nextKey = "";
function showNext() {
  const current = Math.max(0, player.lead?.song.index ?? state.current ?? 0);
  // Two songs, and the first whose words can still be changed.
  const ahead = (state.segments ?? []).slice(current + 1), coming = ahead.slice(0, 2);
  const open = ahead.find(segment => segment.status === "planned");
  if (open && state.station.vocals !== "instrumental" && !coming.includes(open)) coming.push(open);
  const key = JSON.stringify(coming.map(s => [s.index, s.status, s.caption, s.lyrics, s.bpm, s.keyscale, s.editable]));
  if (key === nextKey) return;
  nextKey = key;
  document.querySelector(".upcoming").hidden = !coming.length;
  $("next").replaceChildren(...coming.map(segment => {
    const item = document.createElement("li"), title = document.createElement("b"), line = document.createElement("span");
    title.textContent = segment.fields.genre;
    const facts = [segment.bpm && `${segment.bpm} BPM`, segment.keyscale, t(segment.status === "ready" ? "state-ready" : segment.status)];
    line.textContent = `${facts.filter(Boolean).join(", ")}. ${segment.caption.split(" Opens with a sparse intro")[0]}`;
    item.append(title, line);
    if (segment.sung || segment.editable) {
      const button = Object.assign(document.createElement("button"), {type: "button", onclick: () => openLyrics(segment)});
      button.textContent = t(segment.editable ? "lyrics-edit" : "lyrics-see");
      item.append(button);
    }
    return item;
  }));
}
function show(reply) {
  state = reply;
  if (state.on_air) {
    if (player.playing && state.player && state.player !== me) { player.stop(); failure = "elsewhere"; }
    else if (state.player === me && failure === "elsewhere") failure = "";
    player.update(state);
  } else if (player.lead) player.stop();
  $("broadcast").textContent = t(state.on_air ? "rebroadcast" : "broadcast");
  $("broadcast").classList.toggle("bronze", !state.on_air);
  $("redirect").hidden = $("off").hidden = !state.on_air;
  $("models").hidden = !state.on_air && (!state.readiness || state.readiness === "stopping");
  $("broadcast").disabled = state.readiness === "stopping";
  showPlaying();
  showWords();
  showNext();
  showExport();
  if (!state.on_air && opened) closeLyrics();
}

let asking = false;
async function round() {
  if (asking) return;
  asking = true;
  const {lead} = player;
  try {
    const reply = lead && player.playing
      ? await api("/position", {player: me, index: lead.song.index, seconds: lead.position})
      : await api("");
    show(await reply.json());
  } catch (error) {
    if (!state.on_air) state = {on_air: false, readiness: null};
    showPlaying();
  } finally { asking = false; }
}

// Spectrum: sixty bands of equal musical width, in segments like a fluorescent display

const BANDS = 60, ROWS = 22, LOWEST = 35, HIGHEST = 16000;
const still = matchMedia("(prefers-reduced-motion: reduce)");
const peaks = new Float32Array(BANDS), levels = new Float32Array(BANDS);
let bins, drawnAt = 0;
function measureBands() {
  const {analyser} = player;
  if (!analyser || !player.playing) { levels.fill(0); return; }
  bins ??= new Uint8Array(analyser.frequencyBinCount);
  analyser.getByteFrequencyData(bins);
  const width = analyser.context.sampleRate / analyser.fftSize, ratio = (HIGHEST / LOWEST) ** (1 / BANDS);
  for (let band = 0; band < BANDS; band++) {
    const low = LOWEST * ratio ** band / width, high = low * ratio;
    let level = 0;
    for (let bin = Math.floor(low); bin <= Math.max(Math.floor(low), Math.ceil(high) - 1); bin++) level = Math.max(level, bins[bin]);
    // Music has less energy per band the higher it is; the tilt lets the top of the display work too.
    levels[band] = level ? Math.min(1, level / 255 * (0.82 + 0.5 * band / BANDS)) : 0;
  }
}
function drawSpectrum(time = 0) {
  requestAnimationFrame(drawSpectrum);
  const idle = !player.playing && !peaks.some(peak => peak > 0.01);
  if (time - drawnAt < (still.matches ? 250 : idle ? 400 : 30)) return;
  drawnAt = time;
  const canvas = $("spectrum"), scale = devicePixelRatio;
  const width = Math.round(canvas.clientWidth * scale), height = Math.round(canvas.clientHeight * scale);
  if (canvas.width !== width || canvas.height !== height) { canvas.width = width; canvas.height = height; }
  measureBands();
  const paint = canvas.getContext("2d");
  paint.clearRect(0, 0, width, height);
  const step = width / BANDS, bar = step * 0.72, row = height / ROWS, cell = Math.max(1, row * 0.62);
  for (let band = 0; band < BANDS; band++) {
    peaks[band] = Math.max(levels[band], peaks[band] - (still.matches ? 1 : 0.012));
    const lit = Math.round(levels[band] * ROWS), top = Math.round(peaks[band] * ROWS) - 1;
    for (let i = 0; i < ROWS; i++) {
      const on = i < lit, peak = i === top && i >= lit;
      paint.fillStyle = on || peak ? i >= ROWS - 4 ? "#ff7440" : i >= ROWS - 9 ? "#ffa04f" : "#ffc274" : "#241a11";
      paint.globalAlpha = peak && !on ? 0.75 : 1;
      paint.fillRect(band * step + (step - bar) / 2, height - (i + 1) * row + (row - cell) / 2, bar, cell);
    }
  }
  paint.globalAlpha = 1;
}

// Start

const saved = JSON.parse(localStorage.getItem(FORM) ?? "null");
fillForm(saved ?? {...EXAMPLE, language: ["gl", "es"].includes(language) ? language : "en"});
form.elements.model.dataset.saved = saved?.model ?? "";
$("volume").value = localStorage.getItem(LEVEL) ?? 0.9;
player.setVolume($("volume").value ** 2);
showForm();
loadModels().catch(() => showForm());
new ResizeObserver(() => showDial()).observe($("dial"));
drawSpectrum();
round();
setInterval(round, 1000);
