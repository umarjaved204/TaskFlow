import { useMutation, useQuery } from '@tanstack/react-query'
import { useRef } from 'react'
import { demoQuery, describe, queryClient, request, sessionQuery, type Session } from '../api'
import { Button } from '../components/Button'
import { Field } from '../components/Field'
import { Logo } from '../components/Logo'
import { useTitle } from '../components/PageHeader'

export function SignIn() {
  useTitle('Sign in')
  const form = useRef<HTMLFormElement>(null)
  const signIn = useMutation({
    mutationFn: (password: string) =>
      request<Session>('/session', { method: 'POST', body: { password } }),
    onSuccess: (session) => queryClient.setQueryData(sessionQuery.queryKey, session),
    onError: () => form.current?.querySelector('input')?.select(),
  })

  const demo = useQuery(demoQuery)
  const startDemo = useMutation({
    mutationFn: () => request<Session>('/session/demo', { method: 'POST' }),
    onSuccess: (session) => queryClient.setQueryData(sessionQuery.queryKey, session),
  })

  return (
    <main className="grid min-h-dvh grid-rows-[auto_1fr] md:grid-cols-2 md:grid-rows-1">
      <div className="flex items-center gap-4 bg-brand p-6 text-white md:flex-col md:justify-center md:text-center">
        <Logo className="size-10 md:size-16" />
        <div>
          <p className="font-display text-section font-semibold md:text-page">TaskFlow</p>
          <p className="text-white/80">Distributed job processing platform</p>
        </div>
      </div>
      <div className="flex justify-center p-6 pt-16 md:items-center md:pt-6">
        <form
          ref={form}
          className="w-full max-w-sm"
          onSubmit={(event) => {
            event.preventDefault()
            signIn.mutate(String(new FormData(event.currentTarget).get('password')))
          }}
        >
          <h1 className="text-page">Welcome back</h1>
          <p className="mt-1 mb-6 text-muted">Sign in with the admin password.</p>
          <Field
            label="Password"
            name="password"
            type="password"
            autoComplete="current-password"
            autoFocus
            required
            error={signIn.isError ? describe(signIn.error) : undefined}
          />
          <Button type="submit" className="mt-4 w-full" disabled={signIn.isPending}>
            {signIn.isPending ? 'Signing in…' : 'Sign in'}
          </Button>
          {demo.data?.available && (
            <div className="mt-8 border-t border-border pt-6">
              <p className="text-muted">No password? Look around. You cannot change anything.</p>
              <Button
                variant="secondary"
                className="mt-4 w-full"
                disabled={startDemo.isPending}
                onClick={() => startDemo.mutate()}
              >
                {startDemo.isPending ? 'Opening…' : 'View demo'}
              </Button>
              {startDemo.isError && (
                <p role="alert" className="mt-2 text-failed">
                  {describe(startDemo.error)}
                </p>
              )}
            </div>
          )}
        </form>
      </div>
    </main>
  )
}
