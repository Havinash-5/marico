class MicrophoneFrames extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Float32Array(Math.round(sampleRate * 0.02));
    this.position = 0;
    this.energy = 0;
  }

  process(inputs) {
    const channel = inputs[0][0];
    if (!channel) return true;
    for (const sample of channel) {
      this.frame[this.position++] = sample;
      this.energy += sample * sample;
      if (this.position === this.frame.length) {
        const samples = this.frame;
        const rms = Math.sqrt(this.energy / samples.length);
        this.frame = new Float32Array(samples.length);
        this.position = 0;
        this.energy = 0;
        this.port.postMessage({samples, rms}, [samples.buffer]);
      }
    }
    return true;
  }
}

registerProcessor("microphone-frames", MicrophoneFrames);
