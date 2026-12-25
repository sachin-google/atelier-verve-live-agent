class PCMProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buffer = new Float32Array();
    this.port.onmessage = (e) => {
      if (e.data === "CLEAR") {
        this.buffer = new Float32Array();
        return;
      }
      const newData = e.data;
      const newBuffer = new Float32Array(this.buffer.length + newData.length);
      newBuffer.set(this.buffer);
      newBuffer.set(newData, this.buffer.length);
      this.buffer = newBuffer;
    };
  }

  process(inputs, outputs) {
    const output = outputs[0];
    if (!output || !output[0]) return true;
    const channelData = output[0];
    if (this.buffer.length >= channelData.length) {
      channelData.set(this.buffer.slice(0, channelData.length));
      this.buffer = this.buffer.slice(channelData.length);
    } else if (this.buffer.length > 0) {
      channelData.set(this.buffer);
      this.buffer = new Float32Array();
    }
    return true;
  }
}

registerProcessor("pcm-processor", PCMProcessor);
