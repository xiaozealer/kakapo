export {}

// Swift injects the app handler at document start. Browser builds have no handler.
// mac.js is type-checked against this interface and runs in the page.
declare global {
  interface Window {
    webkit?: {
      messageHandlers?: {
        app?: { postMessage(message: { do: 'bars' | 'drag' | 'zoom' }): void }
        pickModelFolder?: { postMessage(message: null): Promise<string | null> }
      }
    }
  }
}
