import { useSyncExternalStore } from 'react'
import { TriangleExclamationPoint, CircleCheck, Info, X, CircleX } from 'lucide-react'
import { confirmStore, dismissToast, toastStore } from '../lib/stores'
import { Modal, cx } from './ui'

export function Toaster() {
  const toasts = useSyncExternalStore(toastStore.subscribe, toastStore.get)
  return (
    <div className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-full max-w-sm flex-col gap-2">
      {toasts.map((t) => (
        <div
          key={t.id}
          role="status"
          className={cx(
            'pointer-events-auto flex items-start gap-3 rounded-lg border bg-white p-3 shadow-lg',
            t.kind === 'error' ? 'border-red-200' : t.kind === 'success' ? 'border-emerald-200' : 'border-slate-200',
          )}
        >
          {t.kind === 'error' ? (
            <CircleX className="mt-0.5 h-4 w-4 flex-none text-red-600" />
          ) : t.kind === 'success' ? (
            <CircleCheck className="mt-0.5 h-4 w-4 flex-none text-emerald-600" />
          ) : (
            <Info className="mt-0.5 h-4 w-4 flex-none text-blue-600" />
          )}
          <div className="min-w-0 flex-1 text-sm">
            {t.title && <div className="font-medium text-slate-900">{t.title}</div>}
            <div className="break-words text-slate-600">{t.message}</div>
          </div>
          <button className="text-slate-400 hover:text-slate-600" onClick={() => dismissToast(t.id)} aria-label="Dismiss">
            <X className="h-4 w-4" />
          </button>
        </div>
      ))}
    </div>
  )
}

export function ConfirmHost() {
  const req = useSyncExternalStore(confirmStore.subscribe, confirmStore.get)
  const close = (ok: boolean) => {
    if (!req) return
    req.resolve(ok)
    confirmStore.set(null)
  }
  return (
    <Modal
      open={!!req}
      onClose={() => close(false)}
      size="sm"
      title={
        <span className="flex items-center gap-2">
          {req?.danger && <TriangleExclamationPoint className="h-4 w-4 text-red-600" />}
          {req?.title}
        </span>
      }
      footer={
        <>
          <button className="btn btn-secondary" onClick={() => close(false)}>
            Cancel
          </button>
          <button autoFocus className={cx('btn', req?.danger ? 'btn-danger' : 'btn-primary')} onClick={() => close(true)}>
            {req?.confirmLabel ?? 'Confirm'}
          </button>
        </>
      }
    >
      <p className="whitespace-pre-line text-sm text-slate-600">{req?.message ?? 'Are you sure?'}</p>
    </Modal>
  )
}
