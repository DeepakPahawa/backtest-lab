import { useEffect, type MutableRefObject } from 'react'

/** What a strategy page passes down to its plan component. `applied` is a preset the user picked
 * (a new `nonce` each time, so picking the same one twice still applies); `onRequest` receives the
 * request the page's controls would send right now, so a preset can save exactly that. */
export interface PinProps<Req> {
  page: string
  applied?: { request: Req; nonce: number } | null
  onRequest?: (req: Req) => void
}

/** Wires a plan component to the preset bar: reports its current request upward, and when a preset
 * is applied loads every control from it; the user presses Run (the same request gives the same numbers). */
export function usePresetBridge<Req extends object>(
  pin: PinProps<Req> | undefined,
  build: () => Req,
  restore: (req: Req, page: string) => void,
  restored: MutableRefObject<boolean>,
) {
  const key = JSON.stringify(build())
  useEffect(() => {
    pin?.onRequest?.(JSON.parse(key) as Req)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])

  const nonce = pin?.applied?.nonce
  useEffect(() => {
    const applied = pin?.applied
    if (!pin || !applied) return
    restored.current = true // a saved run arriving later must not overwrite the preset
    restore(applied.request, pin.page)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nonce])
}
