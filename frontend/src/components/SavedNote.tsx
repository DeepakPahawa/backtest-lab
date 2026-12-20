import { istDateTime } from '../lib/format'

/** One line under a strategy page's Settings: when the shown result was saved. */
export function SavedNote({ savedAt, fresh }: { savedAt: string; fresh: boolean }) {
  return (
    <p className="mt-2 text-sm text-ink-3">
      {fresh ? 'Calculated and saved' : 'Last saved run'} · {istDateTime(savedAt)}.{' '}
      {fresh
        ? 'It opens again the next time you visit this page.'
        : 'Shown as saved, not recalculated: press Run to use the latest data.'}
    </p>
  )
}
