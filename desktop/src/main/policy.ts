import { createHash, X509Certificate } from 'node:crypto'

export function matchesPin(host: string, pem: string, pin: string) {
  try {
    return host === '127.0.0.1' && createHash('sha256').update(new X509Certificate(pem).raw).digest('hex') === pin
  } catch { return false }
}

export function owned(url: string, origin: string) {
  try {
    const target = new URL(url)
    return target.protocol === 'https:' && target.origin === origin && !target.username && !target.password
  } catch { return false }
}

export function allowedResource(url: string, origin: string) {
  return owned(url, origin) || url.startsWith('blob:' + origin + '/') || url.startsWith('data:')
}

export function approvedLink(url: string) {
  try {
    const target = new URL(url)
    return target.protocol === 'https:' && !target.username && !target.password &&
      (target.origin === 'https://huggingface.co' ||
       (target.origin === 'https://github.com' && /^\/xiaozealer\/kakapo(\/|$)/.test(target.pathname)))
  } catch { return false }
}
