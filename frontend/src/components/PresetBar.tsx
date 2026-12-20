import { useState } from 'react'
import { usePresets, type Preset } from '../api/hooks'
import { istDateTime } from '../lib/format'
import { INPUT } from './styles'

/**
 * Top-right of a strategy page: pick a saved preset (every setting of the page, exactly as it was
 * sent) to load it into the controls (then press Run), or save the current settings. Saving under a name that
 * already exists adds the next version of it, so earlier versions are never lost.
 */
export function PresetBar<Req extends object>({
  page,
  universe,
  current,
  onApply,
}: {
  page: string
  universe: 'etf' | 'stock'
  current: Req | null
  onApply: (req: Req) => void
}) {
  const { list, save, remove } = usePresets<Req>(page, universe)
  const [selected, setSelected] = useState('')
  const [naming, setNaming] = useState(false)
  const [name, setName] = useState('')
  const [note, setNote] = useState('')
  const items: Preset<Req>[] = list.data ?? []
  const chosen = items.find((p) => p.id === selected)
  const names = [...new Set(items.map((p) => p.name))]

  const pick = (id: string) => {
    setSelected(id)
    setNote('')
    const p = items.find((x) => x.id === id)
    if (p) {
      onApply(p.request)
      setNote(`Loaded ${p.name} v${p.version}: press Run`)
    }
  }

  const doSave = () => {
    if (!current || !name.trim()) return
    save.mutate(
      { name: name.trim(), request: current },
      {
        onSuccess: (p) => {
          setSelected(p.id)
          setNaming(false)
          setNote(`Saved as ${p.name} v${p.version}`)
        },
      },
    )
  }

  const err = save.error ?? remove.error ?? list.error

  return (
    <div className="ml-auto flex flex-wrap items-center justify-end gap-2 text-sm">
      {note && <span className="text-xs text-ink-3">{note}</span>}
      {naming ? (
        <>
          <input
            list={`preset-names-${page}-${universe}`}
            value={name}
            onChange={(e) => setName(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && doSave()}
            placeholder="Preset name (same name = new version)"
            aria-label="Preset name"
            className={`${INPUT} w-64 py-1`}
            autoFocus
          />
          <datalist id={`preset-names-${page}-${universe}`}>
            {names.map((n) => (
              <option key={n} value={n} />
            ))}
          </datalist>
          <button
            type="button"
            onClick={doSave}
            disabled={!current || !name.trim() || save.isPending}
            className="rounded-lg bg-accent px-3 py-1 font-medium text-on-accent disabled:opacity-50"
          >
            {save.isPending ? 'Saving…' : 'Save'}
          </button>
          <button type="button" onClick={() => setNaming(false)} className="px-2 py-1 text-ink-3">
            Cancel
          </button>
        </>
      ) : (
        <>
          <select
            value={selected}
            onChange={(e) => pick(e.target.value)}
            aria-label="Saved settings"
            className={`${INPUT} max-w-64 py-1`}
          >
            <option value="">{items.length ? 'Saved settings…' : 'No saved settings yet'}</option>
            {names.map((n) => (
              <optgroup key={n} label={n}>
                {items
                  .filter((p) => p.name === n)
                  .sort((a, b) => b.version - a.version)
                  .map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name} · v{p.version} · {istDateTime(p.created_at)}
                    </option>
                  ))}
              </optgroup>
            ))}
          </select>
          {chosen && (
            <button
              type="button"
              onClick={() => pick(chosen.id)}
              className="px-2 py-1 text-ink-3 hover:text-ink"
              aria-label="Reload selected preset"
              title="Put this preset's saved settings back, discarding changes you made"
            >
              Reload
            </button>
          )}
          {chosen && (
            <button
              type="button"
              onClick={() => {
                if (!window.confirm(`Delete ${chosen.name} v${chosen.version}?`)) return
                remove.mutate(chosen.id)
                setSelected('')
              }}
              className="px-2 py-1 text-ink-3 hover:text-ink"
              aria-label="Delete selected preset"
            >
              Delete
            </button>
          )}
          <button
            type="button"
            onClick={() => {
              setName(chosen?.name ?? '')
              setNote('')
              setNaming(true)
            }}
            disabled={!current}
            className="rounded-lg border border-line-strong px-3 py-1 font-medium text-ink disabled:opacity-50"
          >
            Save settings
          </button>
        </>
      )}
      {err && <span className="basis-full text-right text-xs text-red-600">{String(err)}</span>}
    </div>
  )
}
