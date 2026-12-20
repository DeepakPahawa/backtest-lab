import { useEffect, useState } from 'react'
import { usePlugins } from '../api/hooks'
import type { JsonSchema, StopMode, TrendOptionsInfo } from '../api/types'
import { INPUT } from './styles'
import { Section } from './ui'
import { LIQUIDITY, type Toggles, type TrendChoice } from '../lib/trendChoice'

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

const EMA_CROSS = 'ema_cross_down'
const emaToken = (fast: number, slow: number) => `${EMA_CROSS}:${fast}:${slow}`

/** The exit strategy: exit signals (sold when ANY ticked one fires), a stop-loss, an optional
 * time exit. Nothing ticked keeps the page's own exits, so leaving it alone changes nothing. */
function ExitStrategy({
  info,
  value,
  onChange,
  enabled,
  onEnabledChange,
}: {
  info: TrendOptionsInfo | undefined
  value: TrendChoice
  onChange: (v: TrendChoice) => void
  enabled: boolean
  onEnabledChange: (on: boolean) => void
}) {
  const modes = info?.stop_modes ?? []
  const rules = info?.exit_rules ?? []
  const signals = value.exit_rules ?? []
  const emaTicked = signals.find((t) => t.startsWith(`${EMA_CROSS}:`))
  const [ema, setEma] = useState(() => {
    const [, f, s] = (emaTicked ?? '').split(':')
    return { fast: Number(f) || 9, slow: Number(s) || 26 }
  })
  if (modes.length === 0) return null
  const mode = modes.find((m) => m.name === value.stop_mode)
  const needsValue =
    value.stop_mode === 'pct' || value.stop_mode === 'trail_pct' || value.stop_mode === 'low_n'
  const noSignal = signals.length === 1 && signals[0] === 'none'
  const toggle = (token: string, on: boolean) =>
    onChange({
      ...value,
      exit_rules: on
        ? [...signals.filter((t) => t !== 'none'), token]
        : signals.filter((t) => t !== token),
    })
  const setEmaLengths = (next: { fast: number; slow: number }) => {
    setEma(next)
    if (emaTicked) {
      onChange({
        ...value,
        exit_rules: signals.map((t) => (t === emaTicked ? emaToken(next.fast, next.slow) : t)),
      })
    }
  }
  const badEma = ema.fast < 2 || ema.fast >= ema.slow || ema.slow > 400
  const stopTitle = modes.find((m) => m.name === value.stop_mode)?.title ?? ''
  const summary = [
    noSignal
      ? 'no exit signal'
      : signals.length === 0
        ? 'page default signal'
        : `${signals.length} signal${signals.length > 1 ? 's' : ''} (any)`,
    stopTitle.toLowerCase(),
    value.exit_target_pct ? `target +${value.exit_target_pct}%` : '',
    value.time_exit_bars ? `after ${value.time_exit_bars} sessions` : '',
  ]
    .filter(Boolean)
    .join(' · ')
  const box = (token: string, title: string, description?: string) => (
    <label key={token} className="flex items-center gap-2 text-sm text-ink-2" title={description}>
      <input
        type="checkbox"
        checked={signals.includes(token)}
        disabled={noSignal}
        onChange={(e) => toggle(token, e.target.checked)}
      />
      {title}
    </label>
  )
  return (
    <Section
      title="Exit strategy"
      summary={summary}
      enabled={enabled}
      onEnabledChange={onEnabledChange}
    >
      <fieldset className="space-y-2">
        <legend className="text-xs text-ink-3">
          Exit signals · sells at the next open when ANY ticked signal fires (none ticked = the
          page&apos;s own exit)
        </legend>
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
          {rules.map((r) => box(r.name, r.title, r.description))}
          {box('strategy', "The strategy's own exit rule")}
          <span className="flex items-center gap-2 text-sm text-ink-2">
            <input
              type="checkbox"
              aria-label="EMA crosses below EMA"
              checked={Boolean(emaTicked)}
              disabled={noSignal || badEma}
              onChange={(e) => toggle(emaToken(ema.fast, ema.slow), e.target.checked)}
            />
            EMA
            <input
              type="number"
              min={2}
              max={399}
              value={ema.fast}
              onChange={(e) => setEmaLengths({ ...ema, fast: Number(e.target.value) })}
              className={`${INPUT} w-20 py-1`}
              aria-label="Fast EMA length"
            />
            crosses below EMA
            <input
              type="number"
              min={3}
              max={400}
              value={ema.slow}
              onChange={(e) => setEmaLengths({ ...ema, slow: Number(e.target.value) })}
              className={`${INPUT} w-20 py-1`}
              aria-label="Slow EMA length"
            />
          </span>
          {badEma && <span className="text-xs text-loss">The fast EMA must be shorter.</span>}
          <label className="flex items-center gap-2 text-sm text-ink-2">
            <input
              type="checkbox"
              checked={noSignal}
              onChange={(e) => onChange({ ...value, exit_rules: e.target.checked ? ['none'] : [] })}
            />
            No exit signal (only stop, target or time)
          </label>
        </div>
      </fieldset>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Labelled label="Stop-loss">
          <select
            value={value.stop_mode}
            onChange={(e) =>
              onChange({
                ...value,
                stop_mode: e.target.value as StopMode,
                stop_value:
                  e.target.value === 'low_n'
                    ? 10
                    : e.target.value === 'default'
                      ? null
                      : (value.stop_value ?? 5),
              })
            }
            className={INPUT}
            aria-label="Stop-loss"
          >
            {modes.map((m) => (
              <option key={m.name} value={m.name}>
                {m.title}
              </option>
            ))}
          </select>
        </Labelled>
        {needsValue && (
          <Labelled label={`Stop value (${mode?.unit || ''})`}>
            <input
              type="number"
              min={value.stop_mode === 'low_n' ? 2 : 0.5}
              max={value.stop_mode === 'low_n' ? 60 : 90}
              step={value.stop_mode === 'low_n' ? 1 : 0.5}
              value={value.stop_value ?? ''}
              onChange={(e) =>
                onChange({
                  ...value,
                  stop_value: e.target.value === '' ? null : Number(e.target.value),
                })
              }
              className={INPUT}
              aria-label="Stop value"
            />
          </Labelled>
        )}
        <Labelled label="Target % above the buy (optional)">
          <input
            type="number"
            min={0.5}
            max={1000}
            step={0.5}
            value={value.exit_target_pct ?? ''}
            placeholder="Page's own target"
            onChange={(e) =>
              onChange({
                ...value,
                exit_target_pct: e.target.value === '' ? null : Number(e.target.value),
              })
            }
            className={INPUT}
            aria-label="Target percent"
          />
        </Labelled>
        <Labelled label="Sell after N sessions (optional)">
          <input
            type="number"
            min={1}
            max={1000}
            value={value.time_exit_bars ?? ''}
            placeholder="No time exit"
            onChange={(e) =>
              onChange({
                ...value,
                time_exit_bars: e.target.value === '' ? null : Number(e.target.value),
              })
            }
            className={INPUT}
            aria-label="Time exit in sessions"
          />
        </Labelled>
      </div>
      <label className="flex items-center gap-2 text-sm text-ink-2">
        <input
          type="checkbox"
          checked={value.use_target}
          onChange={(e) => onChange({ ...value, use_target: e.target.checked })}
        />
        Also sell at the page&apos;s own profit target when no target % is set (untick to exit only
        by the signal, stop or time)
      </label>
    </Section>
  )
}

export function TrendOptions({
  info,
  value,
  onChange,
  lockStrategy = false,
  toggles,
  onToggles,
}: {
  info: TrendOptionsInfo | undefined
  value: TrendChoice
  onChange: (v: TrendChoice) => void
  /** Which optional blocks are switched on; each block's settings only apply while on. */
  toggles: Toggles
  onToggles: (t: Toggles) => void
  /** A strategy page: the strategy is the page's own, shown but not changeable. */
  lockStrategy?: boolean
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
  const liquid = props.filter(([n]) => LIQUIDITY.includes(n))
  const main = props.filter(([n]) => !LIQUIDITY.includes(n))
  const groups = [
    { title: 'Strategy parameters', open: true, items: main, key: null },
    { title: 'Liquidity floor', open: false, items: liquid, key: 'liquidity' as const },
  ].filter((g) => g.items.length > 0)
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
          {lockStrategy ? (
            <span className={`${INPUT} bg-surface-2`} aria-label="Strategy">
              {strategy}
            </span>
          ) : (
            <select
              value={strategy}
              onChange={(e) =>
                onChange({ ...value, strategy: e.target.value, strategy_params: {} })
              }
              className={INPUT}
              aria-label="Strategy"
            >
              {(info?.strategies ?? []).map((s) => (
                <option key={s.name} value={s.name}>
                  {s.name}
                </option>
              ))}
            </select>
          )}
        </Labelled>
        {yearSelect('start_year', 'From year', 'First stored year')}
        {yearSelect('end_year', 'To year', 'Last stored year')}
      </div>
      {(info?.entry_filters?.length ?? 0) > 0 && (
        <Section
          title="Entry filters"
          enabled={toggles.filters}
          onEnabledChange={(on) => onToggles({ ...toggles, filters: on })}
          summary={chosen.length ? `${chosen.length} ticked (all must pass)` : 'none'}
        >
          <p className="text-xs text-ink-3">The buy signal must also pass every filter you tick.</p>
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
                      // ticking "RSI above" with the level blank starts at 50
                      ...(e.target.checked && f.name === 'rsi_above' && value.rsi_above == null
                        ? { rsi_above: 50 }
                        : {}),
                    })
                  }
                />
                {f.title}
                {f.name === 'rsi_above' && chosen.includes(f.name) && (
                  <input
                    type="number"
                    min={0}
                    max={100}
                    placeholder="level"
                    value={value.rsi_above ?? ''}
                    onChange={(e) =>
                      onChange({
                        ...value,
                        rsi_above: e.target.value === '' ? null : Number(e.target.value),
                      })
                    }
                    className={`${INPUT} w-20 py-1`}
                    aria-label="RSI level"
                  />
                )}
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
        </Section>
      )}
      <ExitStrategy
        info={info}
        value={value}
        onChange={onChange}
        enabled={toggles.exits}
        onEnabledChange={(on) => onToggles({ ...toggles, exits: on })}
      />
      {groups.map((g) => (
        <Section
          key={g.title}
          title={g.title}
          summary={`${g.items.length} setting${g.items.length > 1 ? 's' : ''}`}
          defaultOpen={g.open}
          enabled={g.key ? toggles[g.key] : undefined}
          onEnabledChange={g.key ? (on) => onToggles({ ...toggles, [g.key]: on }) : undefined}
        >
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {g.items.map(([name, sch]) => (
              <ParamInput
                key={`${strategy}:${name}`}
                name={name}
                schema={sch}
                value={
                  (value.strategy_params[name] ?? sch.default ?? '') as number | string | boolean
                }
                onChange={(v) =>
                  onChange({ ...value, strategy_params: { ...value.strategy_params, [name]: v } })
                }
              />
            ))}
          </div>
        </Section>
      ))}
    </div>
  )
}
