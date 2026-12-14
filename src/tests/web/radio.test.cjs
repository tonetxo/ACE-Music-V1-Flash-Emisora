// The radio's mixing decisions, and whole fades on a simulated audio clock.
const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const {pathToFileURL} = require('node:url');

const load = import(pathToFileURL(path.resolve(__dirname, '../../web/radio/player.js')));
const song = (index, more = {}) => ({
  index, session_id: `song-${index}`, status: 'ready', playable: true, complete: true,
  enter: 0, leave: 100, available: 101, gain: 0.8, ...more,
});

test('both sides of a crossfade keep a constant power', async () => {
  const {fadeCurve} = await load;
  const up = fadeCurve(true), down = fadeCurve(false);
  for (let i = 0; i < up.length; i++) assert.ok(Math.abs(up[i] ** 2 + down[i] ** 2 - 1) < 1e-6);
  assert.deepEqual([up[0], down[0]], [0, 1]);
  assert.ok(Math.abs(fadeCurve(true, 0.5).at(-1) - 0.5) < 1e-6);
});

test('the knee leaves quiet sound alone and never reaches full scale', async () => {
  const {kneeCurve} = await load;
  const curve = kneeCurve(), at = x => curve[Math.round((x / 2 + 1) / 2 * (curve.length - 1))];
  assert.ok(Math.abs(at(0.5) - 0.5) < 1e-3);
  assert.ok(Math.abs(at(-0.7) + 0.7) < 1e-3);
  assert.ok(curve.every(value => Math.abs(value) < 1));
  assert.ok(curve.every((value, i) => !i || value >= curve[i - 1]));
});

test('songs left out are passed over, and a planned one is waited for', async () => {
  const {following} = await load;
  const planned = song(2, {status: 'planned', playable: false});
  assert.equal(following([song(0), song(1, {status: 'failed', playable: false}), song(2)], 0).index, 2);
  assert.equal(following([song(0), song(1, {status: 'failed', playable: false}), planned], 0), null);
  assert.equal(following([song(0)], 0), null);
});

test('a fade begins when the song has as much left as the fade lasts', async () => {
  const {fadeNow} = await load;
  const now = more => fadeNow({position: 50, song: song(0), cued: 30, fade: 6, skip: false, starved: false, ...more});
  assert.equal(now(), 0);
  assert.equal(now({position: 94}), 6);
  assert.equal(now({position: 97}), 3);
  assert.equal(now({position: 100}), 0.05);
  assert.equal(now({position: 94, cued: null}), 0);
  assert.equal(now({position: 94, cued: 1}), 0);
  assert.equal(now({position: 94, song: song(0, {complete: false, leave: null})}), 0);
  assert.equal(now({skip: true}), 2);
  assert.equal(now({skip: true, fade: 0}), 0.05);
});

// Enough of the Web Audio API to run the decks; the worklet only advances while it has samples.
function fakeAudio() {
  const contexts = [];
  const param = () => ({value: 0, curves: [], cancelScheduledValues() {}, setTargetAtTime() {},
    setValueCurveAtTime(curve, at, seconds) { this.curves.push({at, seconds, from: curve[0], to: curve.at(-1)}); this.value = curve.at(-1); }});
  const node = () => ({gain: param(), connect() {}, disconnect() {}, frequencyBinCount: 4096});
  global.AudioContext = class {
    constructor() { this.currentTime = 0; this.nodes = []; this.running = false; contexts.push(this); }
    audioWorklet = {addModule: async () => {}};
    createGain() { return node(); }
    createWaveShaper() { return node(); }
    createAnalyser() { return node(); }
    async resume() { this.running = true; }
    async suspend() { this.running = false; }
    tick(seconds) {
      if (!this.running) return;
      this.currentTime += seconds;
      for (const worklet of [...this.nodes]) worklet.tick(seconds);
    }
  };
  global.AudioWorkletNode = class {
    constructor(context) {
      context.nodes.push(this);
      Object.assign(this, {position: 0, end: 0, play: false, finished: false});
      this.port = {postMessage: data => {
        if (data.kind === 'seek') { this.position = data.position; this.end = data.position; }
        if (data.kind === 'chunk') { assert.equal(data.start, this.end); this.end = data.end; }
        if (data.kind === 'play') this.play = data.value;
        if (data.kind === 'end') this.finished = true;
        if (data.kind === 'reset') context.nodes.splice(context.nodes.indexOf(this), 1);
      }};
    }
    connect() {}
    disconnect() {}
    tick(seconds) {
      if (!this.play) return;
      const target = this.position + seconds * 48000;
      this.position = Math.min(this.end, target);
      const state = target <= this.end ? 'playing' : this.finished ? 'ended' : 'buffering';
      this.port.onmessage({data: {state, position: this.position}});
    }
  };
  return contexts;
}

async function station(segments) {
  const {StationPlayer} = await load;
  const contexts = fakeAudio();
  const player = new StationPlayer({
    read: async (_, start, end) => new Float32Array((end - start) * 2).buffer, onChange: error => { if (error) throw error; },
  });
  player.update({segments, current: -1, position: 0, station: {crossfade_seconds: 6}});
  await player.play();
  const [context] = contexts;
  const run = async (seconds, each = () => {}) => {
    for (let i = 0; i < seconds * 10; i++) {
      context.tick(0.1);
      each();
      await new Promise(setImmediate);
    }
  };
  return {player, context, run};
}

test('songs follow each other with overlapping fades and no silence', async () => {
  const {player, context, run} = await station([song(0), song(1, {enter: 2}), song(2)]);
  let quiet = 0, decks = 0;
  await run(250, () => {
    if (player.waiting && player.lead?.song.index < 2) quiet += 0.1;
    decks = Math.max(decks, context.nodes.length);
  });
  assert.equal(player.lead.song.index, 2);
  assert.ok(quiet < 0.3, `${quiet} seconds without sound`);
  // Songs that have been played are released.
  assert.ok(decks <= 3 && context.nodes.length === 1);
});

test('pausing holds the fade and the position', async () => {
  const {player, context, run} = await station([song(0), song(1)]);
  await run(96);
  assert.equal(player.lead.song.index, 1);
  assert.ok(player.leaving);
  const position = player.lead.position;
  await player.pause();
  await run(20);
  assert.equal(player.lead.position, position);
  assert.ok(player.leaving);
  await player.play();
  await run(8);
  assert.equal(player.leaving, null);
});

test('a skip waits for the next song to be ready', async () => {
  const waiting = song(1, {playable: false, status: 'generating', complete: false, available: 0});
  const {player, run} = await station([song(0), waiting]);
  await run(5);
  player.skip();
  await run(5);
  assert.equal(player.lead.song.index, 0);
  player.update({segments: [song(0), song(1)], current: 0, position: 10, station: {crossfade_seconds: 6}});
  await run(1);
  assert.equal(player.lead.song.index, 1);
});

test('a song still being written goes on as its audio arrives', async () => {
  const writing = song(0, {complete: false, leave: null, available: 20});
  const {player, run} = await station([writing]);
  await run(15);
  assert.equal(player.waiting, false);
  player.update({segments: [{...writing, available: 60}], current: 0, position: 15, station: {crossfade_seconds: 6}});
  await run(30);
  assert.ok(player.lead.position > 44 && !player.waiting);
});

test('a reloaded page goes on where the station was', async () => {
  const {StationPlayer} = await load;
  fakeAudio();
  const player = new StationPlayer({read: async (_, s, e) => new Float32Array((e - s) * 2).buffer, onChange() {}});
  player.update({segments: [song(0), song(1)], current: 1, position: 33, station: {crossfade_seconds: 6}});
  await player.play();
  assert.deepEqual([player.lead.song.index, player.lead.position], [1, 33]);
});
