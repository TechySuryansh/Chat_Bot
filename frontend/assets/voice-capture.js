/* Downsample mono microphone audio to signed little-endian 16 kHz PCM. */
class NexaCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.phase = 0;
    this.total = 0;
    this.count = 0;
    this.size = 0;
    this.frame = new ArrayBuffer(1280);
    this.view = new DataView(this.frame);
  }

  process(inputs) {
    const samples = inputs[0]?.[0];
    if (!samples) return true;
    for (const sample of samples) {
      this.total += sample;
      this.count += 1;
      this.phase += 16000;
      if (this.phase < sampleRate) continue;
      this.phase -= sampleRate;
      const value = Math.max(-1, Math.min(1, this.total / this.count));
      this.view.setInt16(this.size, value < 0 ? value * 32768 : value * 32767, true);
      this.size += 2;
      this.total = 0;
      this.count = 0;
      if (this.size === this.frame.byteLength) {
        this.port.postMessage(this.frame, [this.frame]);
        this.frame = new ArrayBuffer(1280);
        this.view = new DataView(this.frame);
        this.size = 0;
      }
    }
    return true;
  }
}

registerProcessor("nexa-capture", NexaCapture);
