// Two decks on one clock: each plays a song through the service page's worklet, and the
// station fades from one to the other.
export const RATE = 48000;
const CHUNK = 10 * RATE;       // Samples of one request.
const AHEAD = 60;              // Seconds kept loaded in front of the playback.
const SKIP_FADE = 2;           // Seconds of the fade when the listener skips a song.
const CUED = 4;                // Seconds the next song must have loaded before a fade begins.
const NOW = 0.05;              // The shortest fade, which only hides the click of a cut.

// Constant power: the squares of both curves add up to one at every moment.
export function fadeCurve(rising, level = 1, points = 129) {
  return Float32Array.from({length: points}, (_, i) => {
    const angle = i / (points - 1) * Math.PI / 2;
    return level * (rising ? Math.sin(angle) : Math.cos(angle));
  });
}

// The knee of acemusic.audio_output.soft_clip, over inputs up to twice full scale: two songs
// near their peaks add up to more than one during a fade.
export function kneeCurve(points = 8193) {
  const top = 10 ** (-0.01 / 20), knee = 10 ** (-2 / 20), room = top - knee;
  return Float32Array.from({length: points}, (_, i) => {
    const x = (i / (points - 1) * 2 - 1) * 2, size = Math.abs(x);
    return size <= knee ? x : Math.sign(x) * (top - room * Math.exp(-(size - knee) / room));
  });
}

// The song after `index`: the first that was not left out, or null while it is only a plan.
export function following(segments, index) {
  const next = segments.slice(index + 1).find(segment => segment.status !== "failed");
  return next?.playable ? next : null;
}

// Seconds of the fade to begin now, or 0 to go on. `cued` are the seconds the next deck has
// loaded, or null without a next song.
export function fadeNow({position, song, cued, fade, skip, starved}) {
  if (cued === null || cued < CUED) return 0;
  if (skip) return Math.min(fade || NOW, SKIP_FADE);
  if (!song.complete) return 0;
  const left = song.leave - position;
  if (left > Math.max(fade, NOW) && !starved) return 0;
  return Math.max(NOW, Math.min(fade, left));
}

class Deck {
  constructor(context, output, read, onReport) {
    this.context = context;
    this.read = read;
    this.node = new AudioWorkletNode(context, "ace-stream-player", {outputChannelCount: [2]});
    this.gain = context.createGain();
    this.gain.gain.value = 0;
    this.node.connect(this.gain);
    this.gain.connect(output);
    this.closed = this.loading = this.ended = false;
    this.state = "paused";
    this.node.port.onmessage = ({data}) => {
      if (this.closed) return;
      this.state = data.state;
      this.position = data.position / RATE;
      onReport(this);
    };
  }
  open(song, from = song.enter) {
    this.song = song;
    this.position = from;
    this.first = this.loaded = Math.round(from * RATE);
    this.node.port.postMessage({kind: "seek", position: this.loaded});
  }
  get limit() {
    return Math.round((this.song.complete ? this.song.leave : this.song.available) * RATE);
  }
  get cued() { return this.ended ? Infinity : this.loaded / RATE - this.position; }
  async fill() {
    if (this.loading || this.ended || this.closed) return;
    this.loading = true;
    try {
      while (!this.closed && this.loaded < this.limit && this.loaded / RATE - this.position < AHEAD) {
        const start = this.loaded, end = Math.min(this.limit, start + CHUNK);
        const samples = new Float32Array(await this.read(this.song.index, start, end));
        if (this.closed) return;
        this.node.port.postMessage({kind: "chunk", start, end, samples}, [samples.buffer]);
        this.loaded = end;
      }
      if (!this.closed && this.song.complete && this.loaded >= this.limit) {
        this.ended = true;
        this.node.port.postMessage({kind: "end"});
      }
    } finally { this.loading = false; }
  }
  play() { this.node.port.postMessage({kind: "play", value: true}); }
  ramp(rising, seconds) {
    const level = rising ? this.song.gain ?? 1 : this.gain.gain.value;
    this.gain.gain.cancelScheduledValues(this.context.currentTime);
    this.gain.gain.setValueCurveAtTime(fadeCurve(rising, level), this.context.currentTime, seconds);
    this.until = this.context.currentTime + seconds;
  }
  close() {
    this.closed = true;
    // The worklet lets go of the song's samples, some 80 MB.
    this.node.port.postMessage({kind: "reset"});
    this.node.disconnect();
    this.gain.disconnect();
  }
}

export class StationPlayer {
  constructor({read, onChange}) {
    this.read = read;
    this.onChange = onChange;
    this.segments = [];
    this.fade = 6;
    this.lead = this.next = this.leaving = null;
    this.playing = this.skipping = false;
    this.level = 0.9;
  }
  async initialize() {
    if (!this.context) {
      this.context = new AudioContext({sampleRate: RATE, latencyHint: "playback"});
      if (!this.context.audioWorklet) throw new Error("secure-page");
      this.mix = this.context.createGain();
      this.mix.gain.value = 0.5;  // The knee's input range is twice full scale.
      const knee = this.context.createWaveShaper();
      knee.curve = kneeCurve();
      knee.oversample = "4x";
      this.volume = this.context.createGain();
      this.volume.gain.value = this.level;
      this.analyser = this.context.createAnalyser();
      this.analyser.fftSize = 8192;
      this.analyser.smoothingTimeConstant = 0.72;
      this.analyser.minDecibels = -84;
      this.analyser.maxDecibels = -18;
      this.mix.connect(knee);
      knee.connect(this.volume);
      knee.connect(this.analyser);
      this.volume.connect(this.context.destination);
      this.ready = this.context.audioWorklet.addModule("/worklet.js");
    }
    await Promise.all([this.context.resume(), this.ready]);
  }
  deck() { return new Deck(this.context, this.mix, this.read, deck => this.report(deck)); }
  get waiting() { return this.playing && (!this.lead || this.lead.state !== "playing"); }
  setVolume(value) {
    this.level = value;
    this.volume?.gain.setTargetAtTime(value, this.context.currentTime, 0.02);
  }
  // The station as the server describes it, about once a second.
  update({segments, current, position, station}) {
    this.segments = segments;
    this.fade = station.crossfade_seconds;
    this.resumeAt = {current, position};
    for (const deck of [this.lead, this.next]) {
      const song = deck && segments[deck.song.index];
      if (song?.session_id === deck?.song.session_id) { if (deck) deck.song = song; }
      else if (deck === this.next) { deck.close(); this.next = null; }
    }
    if (this.playing) this.advance();
  }
  async play() {
    await this.initialize();
    this.playing = true;
    this.advance();
  }
  async pause() {
    this.playing = false;
    // Stopping the clock also holds a fade where it is.
    await this.context?.suspend();
    this.onChange();
  }
  skip() { this.skipping = true; this.advance(); }
  stop() {
    for (const deck of [this.lead, this.next, this.leaving]) deck?.close();
    this.lead = this.next = this.leaving = null;
    this.playing = this.skipping = false;
    this.context?.suspend();
  }
  begin() {
    const {current = -1, position = 0} = this.resumeAt ?? {};
    const song = current >= 0 ? this.segments[current] : following(this.segments, -1);
    if (!song?.playable) return;
    this.lead = this.deck();
    this.lead.open(song, current >= 0 ? Math.max(song.enter, position) : song.enter);
    this.lead.ramp(true, 0.3);
    this.lead.play();
  }
  advance() {
    if (this.leaving && this.context.currentTime >= this.leaving.until) {
      this.leaving.close();
      this.leaving = null;
    }
    if (!this.lead) this.begin();
    if (!this.lead) { this.onChange(); return; }
    const song = following(this.segments, this.lead.song.index);
    if (song && !this.next) {
      this.next = this.deck();
      this.next.open(song);
    }
    for (const deck of [this.lead, this.next]) deck?.fill().catch(error => this.onChange(error));
    if (!this.leaving) {
      const seconds = fadeNow({
        position: this.lead.position, song: this.lead.song, cued: this.next ? this.next.cued : null,
        fade: this.fade, skip: this.skipping, starved: this.lead.state === "ended",
      });
      if (seconds) this.cross(seconds);
    }
    this.onChange();
  }
  cross(seconds) {
    this.leaving = this.lead;
    this.lead = this.next;
    this.next = null;
    this.skipping = false;
    this.leaving.ramp(false, seconds);
    this.lead.ramp(true, seconds);
    this.lead.play();
  }
  // The worklet reports some thirty times a second, also when the page is in the background.
  report(deck) { if (deck === this.lead && this.playing) this.advance(); }
}
