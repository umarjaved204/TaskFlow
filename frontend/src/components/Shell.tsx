import { useMutation, useQuery } from '@tanstack/react-query'
import { Eye, LogOut, Menu, X, type LucideIcon } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Link, NavLink, Outlet, useLocation, useMatch, useNavigate } from 'react-router'
import { applicationsQuery, describe, endSession, request, type Application } from '../api'
import { useIsDemo } from '../demo'
import { APPLICATION_SCREENS, GLOBAL_SCREENS } from '../screens'
import { Button } from './Button'
import { Logo } from './Logo'

const STORAGE_KEY = 'taskflow:application'

// Browsers can refuse storage. Then the choice lasts until the page is reloaded.
function readLastUsed(): string | null {
  try {
    return localStorage.getItem(STORAGE_KEY)
  } catch {
    return null
  }
}

function writeLastUsed(id: string) {
  try {
    localStorage.setItem(STORAGE_KEY, id)
  } catch {
    // See above.
  }
}

/** What the screens inside the shell can read with useOutletContext. */
export type ShellContext = { application?: Application }

export function Shell() {
  const { data: applications, isError } = useQuery(applicationsQuery)
  const isDemo = useIsDemo()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const match = useMatch('/applications/:applicationId/*')
  // Of /applications/:applicationId/jobs/:jobId. The page of the application itself has neither.
  const [section = '', item] = match?.params['*']?.split('/') ?? []
  const [lastUsed, setLastUsed] = useState(readLastUsed)

  const inAddress = applications?.find(({ id }) => id === match?.params.applicationId)
  if (inAddress && inAddress.id !== lastUsed) setLastUsed(inAddress.id)
  useEffect(() => {
    if (lastUsed) writeLastUsed(lastUsed)
  }, [lastUsed])
  const application =
    inAddress ?? applications?.find(({ id }) => id === lastUsed) ?? applications?.[0]

  const screen =
    GLOBAL_SCREENS.find(({ path }) => path === pathname) ??
    APPLICATION_SCREENS.find(({ path }) => path === (match ? section : pathname.slice(1)))

  function choose(id: string) {
    setLastUsed(id)
    if (match) void navigate(`/applications/${id}/${section}`)
  }

  return (
    <div className="md:grid md:min-h-dvh md:grid-cols-[72px_minmax(0,1fr)] lg:grid-cols-[248px_minmax(0,1fr)]">
      <a
        href="#content"
        className="sr-only z-20 rounded-full bg-primary px-4 py-2 text-white focus:not-sr-only focus:fixed focus:top-3 focus:left-3"
      >
        Skip to content
      </a>
      <aside className="hidden border-r border-border bg-surface-muted md:block">
        <div className="sticky top-0 max-h-dvh overflow-y-auto">
          <Navigation application={application} compact />
        </div>
      </aside>
      <div className="min-w-0">
        <header className="sticky top-0 z-10 flex h-16 items-center gap-3 border-b border-border bg-surface px-4 md:px-6 lg:px-8">
          <Drawer>
            <Navigation application={application} />
          </Drawer>
          <nav aria-label="Breadcrumb" className="mr-auto hidden min-w-0 md:block">
            <ol className="flex gap-2 text-muted">
              <li className="truncate">
                {match ? (
                  <Link to={`/applications/${match.params.applicationId}`} className="hover:underline">
                    {inAddress?.name}
                  </Link>
                ) : (
                  'All applications'
                )}
              </li>
              <li aria-hidden>/</li>
              {match && !section ? (
                <li aria-current="page" className="whitespace-nowrap text-text">
                  {isDemo ? 'Application' : 'API keys'}
                </li>
              ) : item && screen ? (
                <li>
                  <Link to={`/applications/${match?.params.applicationId}/${screen.path}`} className="hover:underline">
                    {screen.label}
                  </Link>
                </li>
              ) : (
                <li aria-current="page" className="whitespace-nowrap text-text">
                  {screen?.label ?? 'Not found'}
                </li>
              )}
            </ol>
          </nav>
          <Picker
            applications={applications}
            failed={isError}
            selected={match ? inAddress : application}
            onChoose={choose}
          />
          <SignOut />
        </header>
        <main id="content" tabIndex={-1} className="mx-auto max-w-[1440px] p-4 outline-none md:p-6 lg:p-8">
          {isDemo && (
            <p className="mb-6 flex items-start gap-2 rounded-input bg-neutral-bg px-4 py-3 text-neutral">
              <Eye aria-hidden className="mt-0.5 size-4 shrink-0" />
              <span>
                <strong>Read-only demo.</strong> The jobs are samples, submitted by a script and run
                by real workers.
              </span>
            </p>
          )}
          <Outlet context={{ application } satisfies ShellContext} />
        </main>
      </div>
    </div>
  )
}

/** On tablets, compact shows only the icons. */
function Navigation({ application, compact }: { application?: Application; compact?: boolean }) {
  const wide = compact ? 'sr-only lg:not-sr-only' : ''
  const isDemo = useIsDemo()

  function item(to: string, label: string, Icon: LucideIcon) {
    return (
      <li key={to}>
        <NavLink
          to={to}
          // The job page also belongs to Jobs. /applications does not cover its applications.
          end={!to.startsWith('/applications/')}
          title={label}
          className={({ isActive }) =>
            `flex h-10 items-center gap-3 rounded-input px-3 transition-colors ${
              compact ? 'justify-center lg:justify-start' : ''
            } ${isActive ? 'bg-selected font-medium' : 'text-muted hover:bg-border hover:text-text'}`
          }
        >
          <Icon aria-hidden className="size-[18px] shrink-0" />
          <span className={wide}>{label}</span>
        </NavLink>
      </li>
    )
  }

  function group(title: string, items: ReactNode) {
    return (
      <div className="mt-4 border-t border-border pt-4">
        <h2 className={`font-sans text-label font-medium tracking-normal text-muted ${wide}`}>
          {/* Its own element, because not-sr-only resets what these classes set. */}
          <span className="block truncate px-3 pb-2" title={title}>
            {title}
          </span>
        </h2>
        <ul className="space-y-1">{items}</ul>
      </div>
    )
  }

  return (
    <nav aria-label="Main" className="p-4 md:p-3 lg:p-4">
      <Link
        to="/"
        className={`flex h-10 items-center gap-3 rounded-input px-1 font-display text-section font-semibold ${
          compact ? 'justify-center lg:justify-start' : ''
        }`}
      >
        <Logo />
        <span className={wide}>TaskFlow</span>
      </Link>
      {group(
        'All applications',
        GLOBAL_SCREENS.filter(({ path }) => !(isDemo && path === '/audit')).map(
          ({ path, label, icon }) => item(path, label, icon),
        ),
      )}
      {group(
        application?.name ?? 'One application',
        APPLICATION_SCREENS.map(({ path, label, icon }) =>
          item(application ? `/applications/${application.id}/${path}` : `/${path}`, label, icon),
        ),
      )}
    </nav>
  )
}

/** The navigation on phones. A modal dialog keeps the focus inside and closes on Escape. */
function Drawer({ children }: { children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    // On a wider screen it would be hidden, but still block the page.
    const wide = matchMedia('(min-width: 48rem)')
    const close = () => dialog.current?.close()
    wide.addEventListener('change', close)
    return () => wide.removeEventListener('change', close)
  }, [])

  return (
    <>
      <Button
        variant="ghost"
        icon
        aria-label="Open navigation"
        className="mr-auto md:hidden"
        onClick={() => dialog.current?.showModal()}
      >
        <Menu aria-hidden className="size-5" />
      </Button>
      <dialog
        ref={dialog}
        aria-label="Navigation"
        className="m-0 h-dvh max-h-none w-[min(300px,85vw)] max-w-none overflow-y-auto border-r border-border bg-surface-muted text-text backdrop:bg-black/40"
        onClick={({ target }) => {
          // A link was followed, or the backdrop was clicked.
          if (target === dialog.current || (target as Element).closest('a')) dialog.current?.close()
        }}
      >
        <Button
          variant="ghost"
          icon
          aria-label="Close navigation"
          className="absolute top-3 right-2"
          onClick={() => dialog.current?.close()}
        >
          <X aria-hidden className="size-5" />
        </Button>
        {children}
      </dialog>
    </>
  )
}

type PickerProps = {
  applications?: Application[]
  failed: boolean
  selected?: Application
  onChoose: (id: string) => void
}

function Picker({ applications, failed, selected, onChoose }: PickerProps) {
  const placeholder = !applications
    ? failed
      ? 'Not available'
      : 'Loading…'
    : applications.length
      ? 'Choose an application'
      : 'No applications'
  return (
    <select
      aria-label="Application"
      value={selected?.id ?? ''}
      disabled={!applications?.length}
      onChange={(event) => onChoose(event.target.value)}
      className="h-10 min-w-0 max-w-64 truncate rounded-input border border-border bg-surface px-3 text-base font-medium disabled:text-muted md:text-body"
    >
      {!selected && (
        <option value="" disabled>
          {placeholder}
        </option>
      )}
      {applications?.map(({ id, name, disabled_at }) => (
        <option key={id} value={id}>
          {disabled_at ? `${name} (disabled)` : name}
        </option>
      ))}
    </select>
  )
}

function SignOut() {
  const signOut = useMutation({
    mutationFn: () => request('/session', { method: 'DELETE' }),
    onSuccess: endSession,
  })
  return (
    <>
      {signOut.isError && (
        <p
          role="alert"
          className="absolute top-full right-4 mt-2 rounded-input bg-failed-bg px-4 py-3 text-failed"
        >
          You are still signed in. {describe(signOut.error)}
        </p>
      )}
      <Button
        variant="ghost"
        icon
        aria-label="Sign out"
        title="Sign out"
        disabled={signOut.isPending}
        onClick={() => signOut.mutate()}
      >
        <LogOut aria-hidden className="size-[18px]" />
      </Button>
    </>
  )
}
