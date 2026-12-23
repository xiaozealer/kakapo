// Mute the live outputs only. Keep decoding, event delivery and playback clocks real.
;(() => {
  const play = HTMLMediaElement.prototype.play
  HTMLMediaElement.prototype.play = function () {
    this.muted = true // Includes detached new Audio() players.
    return play.call(this)
  }
  for (const event of ['loadstart', 'play', 'volumechange']) {
    document.addEventListener(
      event,
      ({ target }) => {
        if (target instanceof HTMLMediaElement && !target.muted) target.muted = true
      },
      true,
    )
  }

  // Leave OfflineAudioContext intact for waveform, pan and mix assertions.
  const Live = window.AudioContext
  window.AudioContext = class extends Live {
    /** @param {AudioContextOptions} [options] */
    constructor(options) {
      super(options)
      const silent = this.createGain()
      silent.gain.value = 0
      silent.connect(this.destination)
      Object.defineProperty(this, 'destination', { value: silent })
    }
  }
})()
