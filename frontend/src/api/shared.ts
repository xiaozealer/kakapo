// Reuse the desktop editor's existing bilingual dictionary, including server messages.
declare function t(key: string, values?: Record<string, string | number>): string
declare function ts(message: string): string
declare function loc(value: Localized): string
declare const LANG: 'en' | 'zh'
export type Localized = string | { en: string; zh?: string } | undefined
export const tr = (key: string, values?: Record<string, string | number>) => t(key, values)
export const local = (v: Localized) => loc(v)
export const serverText = (s: string) => ts(s)
export const lang = () => LANG
