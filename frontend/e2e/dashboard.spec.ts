import { randomUUID } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'

const PASSWORD = process.env.TASKFLOW_ADMIN_PASSWORD ?? ''
const ADMIN = '/api/admin/v1'
const SCREENS = [
  ['/', 'Overview'],
  ['/analytics', 'Analytics'],
  ['/workers', 'Workers'],
  ['/applications', 'Applications'],
  ['/audit', 'Audit log'],
] as const
const APPLICATION_SCREENS = [
  ['jobs', 'Jobs'],
  ['failed', 'Failed jobs'],
  ['queues', 'Queues'],
  ['schedules', 'Schedules'],
] as const

const title = (page: Page, name: string) => page.getByRole('heading', { name, level: 1, exact: true })
const picker = (page: Page) => page.getByRole('combobox', { name: 'Application' })

async function signIn(page: Page, path = '/') {
  await page.goto(path)
  await page.getByLabel('Password').fill(PASSWORD)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible()
}

/** Changes something through the admin API, with the session of the page. */
async function post(page: Page, path: string, data?: object) {
  const { csrf_token } = await (await page.request.get(`${ADMIN}/session`)).json()
  const headers = { Origin: new URL(page.url()).origin, 'X-CSRF-Token': csrf_token }
  const response = await page.request.post(`${ADMIN}${path}`, { data, headers })
  expect(response.ok(), await response.text()).toBe(true)
  return response.json()
}

async function createApplication(page: Page): Promise<{ id: string; name: string }> {
  return post(page, '/applications', { name: `browser-${randomUUID()}` })
}

test.beforeAll(() => {
  if (!PASSWORD) throw new Error('Set TASKFLOW_ADMIN_PASSWORD to the password of the running stack')
})

test('signs in, survives a reload and signs out', async ({ page }) => {
  await page.goto('/')
  await page.getByLabel('Password').fill('not the password')
  await page.keyboard.press('Enter')
  await expect(page.getByRole('alert')).toHaveText('Wrong password.')
  await signIn(page)
  await page.reload()
  await expect(title(page, 'Overview')).toBeVisible()

  const { cookies } = await page.context().storageState()
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByLabel('Password')).toBeVisible()
  await page.context().addCookies(cookies)
  expect((await page.request.get(`${ADMIN}/session`)).status()).toBe(401)
})

test('every address opens its screen, also after a reload', async ({ page }) => {
  const violations: string[] = []
  page.on('console', (message) => {
    if (message.text().includes('Content Security Policy')) violations.push(message.text())
  })
  await signIn(page)
  const { id } = await createApplication(page)
  const all = [
    ...SCREENS,
    ...APPLICATION_SCREENS.map(([path, name]) => [`/applications/${id}/${path}`, name] as const),
  ]
  for (const [path, name] of all) {
    await page.goto(path)
    await expect(title(page, name)).toBeVisible()
    await expect(page).toHaveTitle(`${name} · TaskFlow`)
  }
  await page.goto('/no-such-screen')
  await expect(title(page, 'Page not found')).toBeVisible()
  expect(violations).toEqual([])
})

test('a session that ends leads to sign-in and back to the same screen', async ({ page }) => {
  await signIn(page)
  const { id } = await createApplication(page)
  await page.goto(`/applications/${id}/queues`)
  await expect(title(page, 'Queues')).toBeVisible()
  await page.context().clearCookies()
  await page.getByLabel('Password').fill(PASSWORD)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(title(page, 'Queues')).toBeVisible()
  expect(new URL(page.url()).pathname).toBe(`/applications/${id}/queues`)
})

test('the picker remembers the application and marks disabled ones', async ({ page }) => {
  await signIn(page)
  const [first, second] = [await createApplication(page), await createApplication(page)]
  await post(page, `/applications/${second.id}/disable`)
  await page.goto(`/applications/${first.id}/queues`)
  await expect(picker(page)).toHaveValue(first.id)
  await picker(page).selectOption({ label: `${second.name} (disabled)` })
  await expect(page).toHaveURL(`/applications/${second.id}/queues`)
  await page.goto('/jobs')
  await expect(page).toHaveURL(`/applications/${second.id}/jobs`)
})

test('if the API stops, the last data stays, marked as out of date', async ({ page }) => {
  await signIn(page)
  await expect(page.getByRole('heading', { name: 'Postgres' })).toBeVisible()
  await page.context().setOffline(true)
  await expect(page.getByText('Out of date.')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Postgres' })).toBeVisible()
  await page.context().setOffline(false)
  await expect(page.getByText('Out of date.')).toBeHidden()
})

test('foreign scripts do not run, other sites cannot frame it, and /docs works', async ({
  page,
}) => {
  await page.goto('/')
  await expect(page.getByLabel('Password')).toBeVisible()
  const blocked = await page.evaluate(async () => {
    const found: string[] = []
    document.addEventListener('securitypolicyviolation', (event) => found.push(event.blockedURI))
    const inline = document.createElement('script')
    inline.textContent = 'document.title = "hacked"'
    const remote = document.createElement('script')
    remote.src = 'https://cdn.jsdelivr.net/npm/left-pad'
    document.head.append(inline, remote)
    await new Promise((resolve) => setTimeout(resolve, 200))
    return found
  })
  expect(blocked).toEqual(['inline', 'https://cdn.jsdelivr.net/npm/left-pad'])
  await expect(page).not.toHaveTitle('hacked')

  const address = new URL('/', page.url()).href
  await page.goto('about:blank')
  await page.setContent(`<iframe src="${address}"></iframe>`)
  await expect.poll(() => page.frames()[1]?.url()).toBe('chrome-error://chromewebdata/')

  await page.goto('/docs')
  await expect(page.getByText('/api/v1/jobs', { exact: true }).first()).toBeVisible()
})

test('works by keyboard', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByLabel('Password')).toBeFocused()
  await page.keyboard.type(PASSWORD)
  await page.keyboard.press('Enter')
  await expect(title(page, 'Overview')).toBeVisible()
  await page.reload()
  await expect(title(page, 'Overview')).toBeVisible()
  await page.keyboard.press('Tab')
  await expect(page.getByRole('link', { name: 'Skip to content' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.locator('#content')).toBeFocused()
  await page.getByRole('link', { name: 'Workers' }).focus()
  await page.keyboard.press('Enter')
  await expect(title(page, 'Workers')).toBeVisible()
})

test('works on a phone', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 })
  await signIn(page)
  const open = page.getByRole('button', { name: 'Open navigation' })
  await open.click()
  const drawer = page.getByRole('dialog', { name: 'Navigation' })
  await expect(drawer).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(drawer).toBeHidden()
  await expect(open).toBeFocused()

  for (const [, name] of SCREENS) {
    await open.click()
    await drawer.getByRole('link', { name, exact: true }).click()
    await expect(drawer).toBeHidden()
    await expect(title(page, name)).toBeVisible()
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    )
    expect(overflow, name).toBe(0)
  }

  // Turning the phone must not leave the page behind an invisible dialog.
  await open.click()
  await page.setViewportSize({ width: 800, height: 360 })
  await picker(page).focus()
  await expect(picker(page)).toBeFocused()
})
