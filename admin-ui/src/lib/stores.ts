// Tiny global stores for toasts and confirm dialogs (usable outside React, e.g. from the QueryClient).

type Listener = () => void

function createStore<T>(initial: T) {
  let state = initial
  const listeners = new Set<Listener>()
  return {
    get: () => state,
    set: (next: T) => {
      state = next
      listeners.forEach((l) => l())
    },
    subscribe: (l: Listener) => {
      listeners.add(l)
      return () => {
        listeners.delete(l)
      }
    },
  }
}

export type ToastKind = 'success' | 'error' | 'info'

export interface ToastItem {
  id: number
  kind: ToastKind
  message: string
  title?: string
}

export const toastStore = createStore<ToastItem[]>([])
let toastSeq = 0

function pushToast(kind: ToastKind, message: string, title?: string, timeoutMs?: number) {
  const id = ++toastSeq
  toastStore.set([...toastStore.get(), { id, kind, message, title }].slice(-5))
  const ttl = timeoutMs ?? (kind === 'error' ? 7000 : 3500)
  window.setTimeout(() => dismissToast(id), ttl)
}

export function dismissToast(id: number) {
  toastStore.set(toastStore.get().filter((t) => t.id !== id))
}

export const toast = {
  success: (message: string, title?: string) => pushToast('success', message, title),
  error: (message: string, title?: string) => pushToast('error', message, title ?? 'Error'),
  info: (message: string, title?: string) => pushToast('info', message, title),
}

export interface ConfirmOptions {
  title: string
  message?: string
  confirmLabel?: string
  danger?: boolean
}

export interface ConfirmRequest extends ConfirmOptions {
  resolve: (ok: boolean) => void
}

export const confirmStore = createStore<ConfirmRequest | null>(null)

export function confirmDialog(opts: ConfirmOptions): Promise<boolean> {
  return new Promise((resolve) => {
    const prev = confirmStore.get()
    if (prev) prev.resolve(false)
    confirmStore.set({ ...opts, resolve })
  })
}
