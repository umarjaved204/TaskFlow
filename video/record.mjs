// Runs in the recorder's container, see record.sh. Films a real browser and a real terminal, which
// stand next to each other on a virtual screen, and logs when and where things happened.
import { execFileSync, spawn } from 'node:child_process'
import { mkdirSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'

const { chromium } = createRequire('/opt/recorder/')('playwright')
const URL = 'http://127.0.0.1:8000'
const KEY = process.env.TASKFLOW_KEY
const SCALE = 1.8 // so that a panel of the video needs no enlarging
const BROWSER = { width: 1280, height: 1140 }
const SCREEN = { width: 3064, height: 2052 }
const only = process.argv[2] // "try" takes one picture of the screen and stops
process.env.DISPLAY = ':99'
mkdirSync('out', { recursive: true })

const sleep = (seconds) => new Promise((done) => setTimeout(done, 1000 * seconds))
const run = (...command) => execFileSync(command[0], command.slice(1), { encoding: 'utf8' }).trim()
const now = () => Date.now() / 1000
const log = { times: {}, boxes: {}, facts: {} }
const mark = (name) => {
  log.times[name] = now()
  console.log(name)
}

const children = []
const start = (...command) => {
  const child = spawn(command[0], command.slice(1), { stdio: ['pipe', 'ignore', 'pipe'] })
  children.push(child)
  return child
}

function terminal(geometry, size) {
  return start(
    ...['xterm', '-geometry', geometry, '-fa', 'JetBrains Mono', '-fs', String(size), '-b', '40'],
    ...['-bg', '#011a14', '-fg', '#e6f5ef', '-cr', '#e6f5ef', '-xrm', 'xterm*color2: #00BC7D'],
    ...['-e', 'env', 'PS1=\\[\\e[32m\\]$\\[\\e[0m\\] ', 'PS2=  ', `TASKFLOW_URL=${URL}`],
    ...['bash', '--norc', '--noprofile'],
  )
}
async function type(child, text, delay) {
  const window = run('xdotool', 'search', '--pid', String(child.pid)).split('\n').at(-1)
  run('xdotool', 'windowfocus', '--sync', window)
  await new Promise((done) =>
    spawn('xdotool', ['type', '--delay', String(delay), '--', text]).on('exit', done),
  )
}

/** Where this text is on the screen, in its pixels. */
async function box(page, name, text, all = false) {
  log.boxes[name] = await page.evaluate(
    ([text, scale, all]) => {
      const main = document.querySelector('main')
      const walker = document.createTreeWalker(main, NodeFilter.SHOW_TEXT)
      const pixels = ({ x, y, width, height }) =>
        [x, y, width, height].map((value) => Math.round(value * scale))
      // React may split the text of a heading into several nodes.
      const found = [...main.querySelectorAll('h2, h3')]
        .filter((heading) => heading.textContent === text)
        .map((heading) => pixels(heading.getBoundingClientRect()))
      while (walker.nextNode()) {
        const at = walker.currentNode.data.indexOf(text)
        if (at < 0) continue
        const range = document.createRange()
        range.setStart(walker.currentNode, at)
        range.setEnd(walker.currentNode, at + text.length)
        found.push(pixels(range.getBoundingClientRect()))
      }
      return all ? found : found[0]
    },
    [text, SCALE, all],
  )
  if (!log.boxes[name]) throw new Error(`"${text}" is not on the page`)
}

start('Xvfb', ':99', '-screen', '0', `${SCREEN.width}x${SCREEN.height}x24`)
await sleep(1)
const context = await chromium.launchPersistentContext('/tmp/browser', {
  headless: false,
  viewport: null,
  ignoreDefaultArgs: ['--enable-automation'],
  args: [
    ...[`--app=${URL}`, '--window-position=0,0', '--no-sandbox', '--hide-scrollbars'],
    ...[`--window-size=${BROWSER.width},${BROWSER.height}`, `--force-device-scale-factor=${SCALE}`],
  ],
})
let film
try {
  const page = context.pages()[0]
  await page.goto(URL)
  // Not with the form, or the browser offers to save the password.
  await page.evaluate(
    (password) =>
      fetch('/api/admin/v1/session', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password }),
      }),
    process.env.ADMIN_PASSWORD,
  )
  await page.reload()
  await page.getByRole('button', { name: 'Sign out' }).waitFor()
  const side = terminal('36x17+2304+0', 23)
  await sleep(2)
  log.facts.window = await page.evaluate(() => [innerWidth, innerHeight, devicePixelRatio])
  console.log(log.facts.window)
  if (only === 'try') {
    run('ffmpeg', '-loglevel', 'error', '-y', '-f', 'x11grab', '-draw_mouse', '0', '-video_size',
      `${SCREEN.width}x${SCREEN.height}`, '-i', ':99', '-frames:v', '1', 'out/try.png')
  } else {
    await record(page, side)
  }
} finally {
  if (film) await stopFilm()
  await context.close()
  for (const child of children) child.kill()
}

async function startFilm() {
  film = start('ffmpeg', '-y', '-f', 'x11grab', '-draw_mouse', '0', '-framerate', '30',
    '-video_size', `${SCREEN.width}x${SCREEN.height}`, '-i', ':99', '-c:v', 'libx264',
    '-preset', 'ultrafast', '-crf', '8', '-pix_fmt', 'yuv444p', 'out/raw.mkv')
  // FFmpeg prints when the first frame was taken, on the same clock as ours.
  await new Promise((done) => {
    let text = ''
    film.stderr.on('data', (data) => {
      text += data
      const found = text.match(/start: (\d{9,}\.\d+)/)
      if (found && !log.times.film) {
        log.times.film = Number(found[1])
        done()
      }
    })
  })
}
async function stopFilm() {
  const child = film
  film = undefined
  await new Promise((done) => {
    child.on('exit', done)
    child.stdin.write('q')
  })
  writeFileSync('out/log.json', JSON.stringify(log, null, 2))
}

async function record(page, side) {
  const get = async (path) => (await page.request.get(`${URL}/api/admin/v1${path}`)).json()
  const app = `/applications/${(await get('/applications')).items[0].id}`
  const jobs = async (query) => (await get(`${app}/jobs?limit=100&${query}`)).items
  const drained = async () => {
    for (const state of ['running', 'queued', 'pending', 'retrying']) {
      if ((await jobs(`status=${state}`)).length) return false
    }
    return true
  }

  // Sample jobs, as in the public demo, until one of each kind has ended.
  const samples = spawn('python3', ['/examples/demo_jobs.py'], {
    env: { ...process.env, TASKFLOW_DEMO_URL: URL, TASKFLOW_DEMO_KEY: KEY },
    stdio: 'ignore',
  })
  children.push(samples)
  await sleep(35)
  await startFilm()
  await page.goto(URL)
  while ((await jobs('status=running')).length < 2) await sleep(0.2)
  await sleep(2)
  mark('overview')
  await sleep(8)
  samples.kill()
  const ended = async (task, state) => (await jobs(`status=${state}`)).find((job) => job.task === task)
  while (!(await ended('flaky', 'completed')) || !(await ended('fail', 'failed'))) await sleep(0.5)
  while (!(await drained())) await sleep(0.5)

  // Submit a job. This terminal covers the browser until it is closed.
  await page.goto(`${URL}${app}/jobs`)
  await sleep(1)
  const large = terminal('82x17+0+0', 28)
  await sleep(1.5)
  mark('curl')
  await sleep(0.5)
  await type(
    large,
    `curl -s $TASKFLOW_URL/api/v1/jobs \\
  -H "Authorization: Bearer $TASKFLOW_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"queue": "emails", "task": "hello",
       "payload": {"name": "Ada"}}' |
  jq '{id, queue, task, status}'
`,
    18,
  )
  mark('curlSent')
  await sleep(3)
  const submitted = (await jobs('')).find((job) => job.task === 'hello')
  log.facts.submitted = submitted.id
  large.kill()
  await sleep(0.7)
  await box(page, 'submitted', submitted.id.slice(-12))
  mark('jobs')
  await sleep(6)

  // A job that worked at its third attempt, and one that never did.
  await page.goto(`${URL}${app}/jobs/${(await ended('flaky', 'completed')).id}`)
  await page.getByRole('heading', { name: 'Attempts' }).evaluate((heading) => heading.scrollIntoView())
  await sleep(1.5)
  await box(page, 'attempt1', 'Attempt 1')
  await box(page, 'attempt3', 'Attempt 3')
  await box(page, 'waits', 'Wait before the next', true) // of attempt 2, then of attempt 1
  mark('retries')
  await sleep(9)
  await page.goto(`${URL}${app}/failed`)
  await sleep(1.5)
  mark('failed')
  await sleep(6)

  // Kill the worker that runs a job.
  await page.goto(`${URL}/workers`)
  await sleep(1)
  const answer = await page.request.post(`${URL}/api/v1/jobs`, {
    headers: { Authorization: `Bearer ${KEY}` },
    data: { queue: 'reports', task: 'sleep', payload: { seconds: 24 } },
  })
  const { id } = await answer.json()
  const short = id.slice(-12)
  await page.getByRole('main').getByText(short).waitFor()
  await sleep(0.3)
  const { host } = (await get('/workers')).items.find((w) => JSON.stringify(w).includes(id))
  const name = run('docker', 'inspect', '--format', '{{.Name}}', host)
  if (!name.startsWith('/taskflow-video-worker-')) throw new Error(`${name} is not ours`)
  Object.assign(log.facts, { job: id, killed: host })
  await box(page, 'jobBefore', short)
  await box(page, 'hostBefore', host)
  mark('workers')
  await sleep(3)
  await type(side, `docker kill ${host}`, 90)
  await sleep(0.5)
  mark('kill')
  await type(side, '\n', 0)

  // What Postgres knows, for each moment that the video claims something about.
  const look = () =>
    run('docker', 'exec', 'taskflow-video-postgres-1', 'psql', '-U', 'taskflow', '-Atc',
      `SELECT round(extract(epoch FROM now()), 2), j.status, j.attempt,
         round(extract(epoch FROM now() - w.last_seen_at), 1),
         round(extract(epoch FROM j.lease_expires_at - now()), 1),
         (SELECT error_type FROM job_attempts WHERE job_id = j.id AND attempt = 1)
       FROM jobs j, workers w WHERE j.id = '${id}' AND w.host = '${host}'`)
  log.facts.states = []
  const dead = page.getByRole('row').filter({ hasText: host }).getByText('Dead')
  while (true) {
    const state = look()
    log.facts.states.push(state)
    if ((await dead.count()) && !log.times.dead) mark('dead')
    if (state.includes('lease_expired') && !log.times.expired) mark('expired')
    if (log.times.dead && log.times.expired) break
    await sleep(0.25)
  }
  await box(page, 'hostDead', host)
  await sleep(5)
  mark('jobPage')
  await page.goto(`${URL}${app}/jobs/${id}`)
  await page.getByRole('main').getByText(id).waitFor()
  await box(page, 'jobAfter', short)
  while ((await get(`${app}/jobs/${id}`)).status !== 'completed') await sleep(0.25)
  await page.getByRole('main').getByText('ran_on').waitFor()
  mark('completed')
  const { result } = await get(`${app}/jobs/${id}`)
  log.facts.ranOn = result.ran_on
  if (result.ran_on === host) throw new Error('The killed worker finished the job')
  await box(page, 'ranOn', `"${result.ran_on}"`)
  await box(page, 'lost', 'lease_expired')
  await sleep(8)
  mark('end')
}
