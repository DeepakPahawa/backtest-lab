import { useEffect } from 'react'
import { usePlugins } from '../api/hooks'
import type { JsonSchema, TrendOptionsInfo } from '../api/types'
import { INPUT } from './styles'
import type { TrendChoice } from '../lib/trendChoice'

function Labelled({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1 text-xs text-ink-3">
      {label}
      {children}
    </label>
  )
}

export function ParamInput({
  name,
  schema,
  value,
  onChange,
}: {
  name: string
  schema: JsonSchema
  value: number | string | boolean
  onChange: (v: number | string | boolean) => void
}) {
  const label = schema.title ?? name
  if (schema.type === 'boolean') {
    return (
      <label className="flex items-center gap-2 text-sm text-ink-2">
        <input
          type="checkbox"
          checked={Boolean(value)}
          onChange={(e) => onChange(e.target.checked)}
        />
        {label}
      </label>
    )
  }
  if (schema.enum) {
    return (
      <Labelled label={label}>
        <select value={String(value)} onChange={(e) => onChange(e.target.value)} className={INPUT}>
          {schema.enum.map((v) => (
            <option key={String(v)} value={String(v)}>
              {String(v)}
            </option>
          ))}
        </select>
      </Labelled>
    )
  }
  const numeric = schema.type === 'integer' || schema.type === 'number'
  return (
    <Labelled label={schema.description ? `${label} · ${schema.description}` : label}>
      <input
        type={numeric ? 'number' : 'text'}
        min={schema.minimum}
        max={schema.maximum}
        value={String(value)}
        onChange={(e) => onChange(numeric ? Number(e.target.value) : e.target.value)}
        className={INPUT}
        aria-label={label}
      />
    </Labelled>
  )
}

export function TrendOptions({
  info,
  value,
  onChange,
}: {
  info: TrendOptionsInfo | undefined
  value: TrendChoice
  onChange: (v: TrendChoice) => void
}) {
  const plugins = usePlugins('strategies')
  const strategy = value.strategy || info?.default_strategy || ''

  // Adopt the server's default strategy once the options arrive.
  useEffect(() => {
    if (info && !value.strategy) onChange({ ...value, strategy: info.default_strategy })
  }, [info, value, onChange])

  const chosen = value.entry_filters ?? [] // a choice saved before filters existed has none
  const schema = plugins.data?.strategies?.find((p) => p.name === strategy)?.params_schema
  const props = Object.entries(schema?.properties ?? {})
  const years =
    info?.first_year != null && info.last_year != null
      ? Array.from({ length: info.last_year - info.first_year + 1 }, (_, i) => info.first_year! + i)
      : []
  const yearSelect = (key: 'start_year' | 'end_year', label: string, blank: string) => (
    <Labelled label={label}>
      <select
        value={value[key] ?? ''}
        onChange={(e) =>
          onChange({ ...value, [key]: e.target.value === '' ? null : Number(e.target.value) })
        }
        className={INPUT}
        aria-label={label}
      >
        <option value="">{blank}</option>
        {years.map((y) => (
          <option key={y} value={y}>
            {y}
          </option>
        ))}
      </select>
    </Labelled>
  )

  return (
    <div className="mt-4 space-y-3">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Labelled label="Strategy (signal)">
          <select
            value={strategy}
            onChange={(e) => onChange({ ...value, strategy: e.target.value, strategy_params: {} })}
            className={INPUT}
            aria-label="Strategy"
          >
            {(info?.strategies ?? []).map((s) => (
              <option key={s.name} value={s.name}>
                {s.name}
              </option>
            ))}
          </select>
        </Labelled>
        {yearSelect('start_year', 'From year', 'First stored year')}
        {yearSelect('end_year', 'To year', 'Last stored year')}
      </div>
      {(info?.entry_filters?.length ?? 0) > 0 && (
        <fieldset className="space-y-2">
          <legend className="text-xs text-ink-3">
            Entry filters · the buy signal must also pass every one you tick
          </legend>
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
            {info!.entry_filters!.map((f) => (
              <label
                key={f.name}
                className="flex items-center gap-2 text-sm text-ink-2"
                title={f.description}
              >
                <input
                  type="checkbox"
                  checked={chosen.includes(f.name)}
                  onChange={(e) =>
                    onChange({
                      ...value,
                      entry_filters: e.target.checked
                        ? [...chosen, f.name]
                        : chosen.filter((n) => n !== f.name),
                    })
                  }
                />
                {f.title}
              </label>
            ))}
            <label className="flex items-center gap-2 text-sm text-ink-2">
              within
              <input
                type="number"
                min={0}
                max={60}
                value={value.filter_within ?? 10}
                onChange={(e) => onChange({ ...value, filter_within: Number(e.target.value) })}
                className={`${INPUT} w-20`}
                aria-label="Filter look-back in bars"
              />
              bars
            </label>
          </div>
        </fieldset>
      )}
      {props.length > 0 && (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {props.map(([name, s]) => (
            <ParamInput
              key={`${strategy}:${name}`}
              name={name}
              schema={s}
              value={(value.strategy_params[name] ?? s.default ?? '') as number | string | boolean}
              onChange={(v) =>
                onChange({ ...value, strategy_params: { ...value.strategy_params, [name]: v } })
              }
            />
          ))}
        </div>
      )}
    </div>
  )
}
