import { useFavorites } from '../context/FavoritesContext'

export function FavoritesStatus() {
  const { ids, pending, error, reload } = useFavorites()
  if (error) {
    return (
      <div className="empty-state" role="status">
        <p>{error}</p>
        {ids === null && (
          <button type="button" className="btn-primary empty-cta" onClick={reload}>Повторить</button>
        )}
      </div>
    )
  }
  if (ids === null && pending) {
    return <p className="empty-state" role="status">Загружаем избранное…</p>
  }
  return null
}
