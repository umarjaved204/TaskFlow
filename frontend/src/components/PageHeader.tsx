import { useEffect, type ReactNode } from 'react'

export function useTitle(title: string) {
  useEffect(() => {
    document.title = `${title} · TaskFlow`
  }, [title])
}

export function PageHeader({ title, children }: { title: string; children?: ReactNode }) {
  useTitle(title)
  return (
    <div className="mb-6">
      <h1 className="text-page">{title}</h1>
      {children && <p className="mt-1 text-muted">{children}</p>}
    </div>
  )
}
