type Options = {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE'
  body?: object
  signal?: AbortSignal
  userId?: string
}

export class AccountApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export function isUnauthorized(error: unknown): boolean {
  return error instanceof AccountApiError && error.status === 401
}

export function isConflict(error: unknown): boolean {
  return error instanceof AccountApiError && error.status === 409
}

export async function accountRequest(path: string, { method = 'GET', body, signal, userId }: Options = {}) {
  const headers = new Headers()
  if (method !== 'GET') headers.set('X-ParkView-Request', '1')
  if (userId) headers.set('X-ParkView-User-Id', userId)
  if (body) headers.set('Content-Type', 'application/json')
  const timeout = AbortSignal.timeout(6000)
  const response = await fetch(`/api/v1${path}`, {
    method,
    headers,
    body: body && JSON.stringify(body),
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    cache: 'no-store',
    credentials: 'same-origin',
  })
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    const message = typeof data?.detail === 'string' ? data.detail : 'Сервер аккаунтов недоступен.'
    throw new AccountApiError(response.status, message)
  }
  return response
}

export async function accountJson<T>(path: string, options?: Options): Promise<T> {
  const response = await accountRequest(path, options)
  return response.json()
}
