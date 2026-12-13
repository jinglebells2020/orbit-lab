const PLAYOUT_BUFFER = Math.ceil(sampleRate * 0.055);
const PROGRESS_INTERVAL = Math.round(sampleRate / 10);
const MAX_START_WAIT = Math.ceil(sampleRate * 0.10);

class BenchPCM extends AudioWorkletProcessor {
  constructor() {
    super();
    this.input = new Int16Array(480);
    this.recorded = 0;
    this.queue = [];
    this.clear();
    this.ready = false;
    this.port.onmessage = ({data}) => {
      if (data.type === "ready") this.ready = true;
      if (data.type === "clear" && (!data.tag || data.tag === this.tag)) this.clear();
      if (data.type === "chunk") {
        if (this.tag && this.tag !== data.tag) this.clear();
        if (this.ended) return;
        this.tag = data.tag;
        const samples = new Int16Array(data.pcm);
        if (!this.buffered) this.firstFrame = currentFrame;
        this.buffered += samples.length;
        this.queue.push(samples);
      }
      if (data.type === "end") {
        if (!this.tag) this.tag = data.tag;
        if (this.tag === data.tag) this.ended = true;
      }
    };
  }

  clear() {
    this.queue.length = 0;
    this.tag = null;
    this.offset = this.played = this.buffered = 0;
    this.lastReport = this.energy = this.differenceEnergy = this.previousSample = this.previousLevel = 0;
    this.firstFrame = 0;
    this.playing = this.ended = false;
  }

  reportProgress() {
    const count = this.played - this.lastReport;
    if (!count) return;
    const level = Math.min(1, 4 * Math.sqrt(this.energy / count));
    const brightness = Math.sqrt(this.differenceEnergy / Math.max(.0001, this.energy));
    const attack = Math.min(1, Math.max(0, level - this.previousLevel) * 1.8 + level * brightness * .75);
    this.port.postMessage({type: "progress", tag: this.tag, samples: this.played, level, attack});
    this.lastReport = this.played;
    this.previousLevel = level;
    this.energy = this.differenceEnergy = 0;
  }

  process(inputs, outputs) {
    if (this.ready && inputs[0][0]) {
      for (const sample of inputs[0][0]) {
        const value = Math.max(-1, Math.min(1, sample));
        this.input[this.recorded++] = value * (value < 0 ? 32768 : 32767);
        if (this.recorded === this.input.length) {
          this.port.postMessage({type: "input", pcm: this.input.buffer}, [this.input.buffer]);
          this.input = new Int16Array(480);
          this.recorded = 0;
        }
      }
    }

    if (!this.playing && this.buffered && (this.ended || this.buffered >= PLAYOUT_BUFFER ||
        currentFrame - this.firstFrame >= MAX_START_WAIT)) this.playing = true;
    const output = outputs[0][0];
    for (let index = 0; this.playing && index < output.length && this.queue.length; index++) {
      const next = this.queue[0];
      const sample = next[this.offset++] / 32768;
      output[index] = sample;
      this.energy += sample * sample;
      const difference = sample - this.previousSample;
      this.differenceEnergy += difference * difference;
      this.previousSample = sample;
      this.played++;
      this.buffered--;
      if (this.offset === next.length) {
        this.queue.shift();
        this.offset = 0;
      }
    }
    if (this.played - this.lastReport >= PROGRESS_INTERVAL || (this.ended && this.buffered === 0)) {
      this.reportProgress();
    }
    if (!this.buffered) this.playing = false;
    if (this.ended && this.buffered === 0) {
      this.port.postMessage({type: "played", tag: this.tag, samples: this.played});
      this.clear();
    }
    return true;
  }
}

registerProcessor("bench-pcm", BenchPCM);
