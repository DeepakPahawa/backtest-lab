/**
 * The one way the UI talks to the API.
 *
 * Rules: every call goes through `api` (typed from openapi.json via schema.d.ts), never a bare
 * fetch; the base URL is `/api`, which the Vite dev proxy forwards to FastAPI. Errors become an
 * `ApiError` carrying FastAPI's `detail`, so pages can show the service's own message.
 */
import createClient from 'openapi-fetch'
import type { paths } from './schema'

export const api = createClient<paths>({ baseUrl: '/api' })

export class ApiError extends Error {
  readonly status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

type Result<T> = { data?: T; error?: unknown; response: Response }

/** Return `data`, or throw an ApiError with the API's `detail` message. */
export async function unwrap<T>(call: Promise<Result<T>>): Promise<T> {
  const { data, error, response } = await call
  if (error !== undefined || !response.ok) {
    const detail =
      error && typeof error === 'object' && 'detail' in error
        ? String((error as { detail: unknown }).detail)
        : response.statusText
    throw new ApiError(response.status, detail || `HTTP ${response.status}`)
  }
  return data as T
}
