// A deck: plays submitted frames from a given moment of the audio clock, so that the bars of two
// songs can meet to the sample. Based on the service page's worklet, which has no start time.
class RadioDeck extends AudioWorkletProcessor {
  constructor() {
    super();
    this.port.onmessage = ({data}) => this.receive(data);
    this.reset();
  }
  reset() {
    this.chunks = [];
    this.position = this.cursor = this.report = 0;
    this.play = this.finished = false;
    this.from = null;
    this.state = "paused";
  }
  receive(data) {
    if (data.kind === "chunk") this.chunks.push(data);
    if (data.kind === "seek") { this.position = data.position; this.cursor = 0; }
    if (data.kind === "end") this.finished = true;
    if (data.kind === "reset") this.reset();
    if (data.kind === "play") {
      this.play = true;
      this.from = data.at === undefined ? null : Math.round(data.at * sampleRate);
      // A message that arrives late enters further on, still on the beat.
      if (this.from !== null && this.from < currentFrame) this.position += currentFrame - this.from;
    }
  }
  process(_inputs, outputs) {
    const channels = outputs[0];
    if (!channels.length) return true;
    const size = channels[0].length;
    let state = this.play ? "buffering" : this.finished && this.state === "ended" ? "ended" : "paused";
    let i = this.from === null ? 0 : Math.max(0, this.from - currentFrame);
    if (this.play && i >= size) state = "cued";
    else if (this.play) {
      for (; i < size; i++) {
        let chunk = this.chunks[this.cursor];
        while (chunk && this.position >= chunk.end) chunk = this.chunks[++this.cursor];
        if (!chunk || this.position < chunk.start) {
          state = this.finished ? "ended" : "buffering";
          if (this.finished) this.play = false;
          break;
        }
        const at = (this.position - chunk.start) * 2;
        for (let c = 0; c < channels.length; c++) channels[c][i] = chunk.samples[at + Math.min(c, 1)];
        this.position++;
        state = "playing";
      }
    }
    if (state !== this.state || ++this.report >= 12) {
      // The position belongs to the end of this block.
      this.port.postMessage({state, position: this.position, time: (currentFrame + size) / sampleRate});
      this.state = state;
      this.report = 0;
    }
    return true;
  }
}
registerProcessor("ace-radio-deck", RadioDeck);
