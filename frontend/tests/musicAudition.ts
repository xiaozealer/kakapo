import { expect, type Locator } from '@playwright/test'

export async function hear(form: Locator, button: RegExp) {
  const play = form.locator('[data-score-repair]').getByRole('button', { name: button })
  await play.press('Enter')
  await expect(play).toHaveAttribute('aria-pressed', 'true')
  // Compare the exact audio playing in the editor, including the other tracks.
  const player = form.locator('audio')
  await expect
    .poll(() =>
      player.evaluate((a: HTMLAudioElement) => !a.paused && a.currentSrc === a.src && a.readyState >= 2),
    )
    .toBe(true)
  return player.evaluate(async (audio: HTMLAudioElement) => {
    const data = await (await fetch(audio.currentSrc)).arrayBuffer()
    return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', data)))
  })
}
