import { useState, type FormEvent } from 'react'
import { Navigate } from 'react-router-dom'
import { Logo } from '../components/Logo'
import { useAuth } from '../context/AuthContext'

export function AuthPage() {
  const { user, login, register, pending } = useAuth()
  const [mode, setMode] = useState<'login' | 'register'>('login')
  const [error, setError] = useState<string | null>(null)
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [phone, setPhone] = useState('')
  const [city, setCity] = useState('Москва')

  if (user) return <Navigate to="/" replace />

  async function onSubmit(event: FormEvent) {
    event.preventDefault()
    if (pending) return
    setError(null)
    const result =
      mode === 'login'
        ? await login({ login: email, password })
        : await register({ name, email, phone, city, password })
    setError(result)
  }

  return (
    <div className="auth-page">
      <section className="auth-hero">
        <div className="auth-hero-top">
          <Logo to="/login" />
        </div>
        <div className="auth-hero-copy">
          <h1>
            Свободное место — за
            <br />
            секунды
          </h1>
          <p>Актуальная схема парковки в реальном времени по данным камер наблюдения.</p>
        </div>
      </section>

      <section className="auth-panel">
        <form className="auth-card" onSubmit={onSubmit}>
          <p className="auth-subtitle">Локальное демо. Используйте тестовые данные, не вводите настоящий пароль.</p>
          {mode === 'login' ? (
            <>
              <h2>Добро пожаловать</h2>
              <p className="auth-subtitle">Войдите, чтобы находить парковку</p>
            </>
          ) : (
            <>
              <h2>Создать аккаунт</h2>
              <p className="auth-subtitle">Зарегистрируйтесь, чтобы сохранять схемы</p>
            </>
          )}

          {mode === 'register' && (
            <>
              <label>
                Имя
                <input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Алексей"
                  autoComplete="name"
                  maxLength={100}
                  required
                />
              </label>
              <label>
                Телефон
                <input
                  value={phone}
                  onChange={(e) => setPhone(e.target.value)}
                  placeholder="+7 900 000-00-00"
                  type="tel"
                  autoComplete="tel"
                  maxLength={40}
                />
              </label>
              <label>
                Город
                <input
                  value={city}
                  onChange={(e) => setCity(e.target.value)}
                  placeholder="Москва"
                  autoComplete="address-level2"
                  maxLength={100}
                  required
                />
              </label>
            </>
          )}

          <label>
            {mode === 'login' ? 'Email или телефон' : 'Email'}
            <input
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="name@mail.ru"
              type={mode === 'login' ? 'text' : 'email'}
              autoComplete="username"
              maxLength={254}
              required
            />
          </label>
          <label>
            Пароль
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="••••••••"
              required
              minLength={mode === 'register' ? 6 : undefined}
              maxLength={256}
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
            />
          </label>

          {error && <div className="auth-error" role="alert">{error}</div>}

          {mode === 'login' ? (
            <>
              <button type="submit" className="btn-primary" disabled={pending}>
                {pending ? 'Входим…' : 'Войти'}
              </button>
              <button
                type="button"
                className="btn-ghost"
                disabled={pending}
                onClick={() => {
                  setMode('register')
                  setError(null)
                  setPassword('')
                }}
              >
                Создать аккаунт
              </button>
            </>
          ) : (
            <>
              <button type="submit" className="btn-primary" disabled={pending}>
                {pending ? 'Создаём аккаунт…' : 'Зарегистрироваться'}
              </button>
              <button
                type="button"
                className="btn-ghost"
                disabled={pending}
                onClick={() => {
                  setMode('login')
                  setError(null)
                  setPassword('')
                }}
              >
                Уже есть аккаунт
              </button>
            </>
          )}
        </form>
      </section>
    </div>
  )
}
