// Turns the recording into a HyperFrames project in video/out/film. Needs FFmpeg, and frontend/ with
// its packages installed, for the fonts. To show the live demo's address at the end:
//   node video/make.mjs taskflow.example.com
import { execFileSync } from 'node:child_process'
import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'

const here = (path) => new URL(path, import.meta.url)
const film = 'out/film/'
const demo = process.argv[2]
const { times, boxes, facts } = JSON.parse(readFileSync(here('out/log.json'), 'utf8'))
const at = (name) => times[name] - times.film

mkdirSync(here(`${film}assets/fonts`), { recursive: true })
for (const font of ['inter', 'inter-tight']) {
  const file = `${font}-latin-wght-normal.woff2`
  copyFileSync(
    here(`../frontend/node_modules/@fontsource-variable/${font}/files/${file}`),
    here(`${film}assets/fonts/${file}`),
  )
}

// Parts of the recorded screen, in its pixels, and when they are needed.
const clips = {
  overview: { x: 0, y: 0, w: 2304, h: 1296, from: at('overview'), to: at('overview') + 8 },
  curl: { x: 0, y: 0, w: 1800, h: 780, from: at('curl'), to: at('curlSent') + 3 },
  jobs: { x: 475, y: 480, w: 1800, h: 820, from: at('jobs'), to: at('jobs') + 6 },
  retries: { x: 475, y: 990, w: 1800, h: 960, from: at('retries'), to: at('retries') + 9 },
  failed: { x: 475, y: 130, w: 1800, h: 820, from: at('failed'), to: at('failed') + 6 },
  workers: { x: 475, y: 330, w: 1800, h: 820, from: at('workers'), to: at('jobPage') },
  side: { x: 2304, y: 0, w: 736, h: 780, from: at('workers'), to: at('kill') + 8 },
  job: { x: 475, y: 130, w: 1800, h: 1910, from: at('jobPage') + 0.7, to: at('end') },
}
for (const [name, { x, y, w, h, from, to }] of Object.entries(clips)) {
  execFileSync('ffmpeg', [
    ...['-loglevel', 'error', '-y', '-ss', String(from), '-to', String(to)],
    ...['-i', 'out/raw.mkv', '-vf', `crop=${w}:${h}:${x}:${y}`, '-c:v', 'libx264', '-crf', '12'],
    ...['-preset', 'fast', '-g', '15', '-pix_fmt', 'yuv420p', '-an', `${film}assets/${name}.mp4`],
  ], { cwd: here('.') })
}

const SPEED = 8
const scenes = [] // each is a panel or a card, and shows from its start until the next one starts
const captions = []
const moves = [] // lines of the timeline
let clipNumber = 0

/** Plays a part of a clip. `offset` is in the seconds of the recording, from the clip's start. */
function play(name, start, seconds, offset = 0, rate = 1) {
  const { w, h } = clips[name]
  const id = `${name}-${++clipNumber}`
  return `<video id="${id}" class="clip" data-start="${start}" data-duration="${seconds}"
    data-media-start="${offset.toFixed(2)}" data-playback-rate="${rate}" data-track-index="1"
    src="assets/${name}.mp4" width="${w}" height="${h}" muted playsinline></video>`
}
/** A frame around a part of the screen, from `start` on. It moves with the clip that it lies on. */
function frame(name, [x, y, w, h], start, end, note = '', space = 10) {
  const clip = clips[name]
  const id = `frame-${++clipNumber}`
  const place = `left:${x - clip.x - space}px;top:${y - clip.y - space}px;width:${w + 2 * space}px;height:${h + 2 * space}px`
  moves.push(`tl.fromTo('#${id}', { opacity: 0 }, { opacity: 1, duration: 0.3 }, ${start})`)
  if (end) moves.push(`tl.to('#${id}', { opacity: 0, duration: 0.2 }, ${end - 0.2})`)
  return `<div id="${id}" class="frame" style="${place}">${note && `<span>${note}</span>`}</div>`
}
const panel = (id, content, width = 1800) =>
  `<div class="panel" style="width:${width}px"><div class="layer" id="${id}">${content}</div></div>`
const scene = (start, content) => scenes.push({ start, content })
const caption = (start, end, text, more = '') => captions.push({ start, end, text, more })

// 1. What it is
scene(0, panel('layer-overview', play('overview', 0, 6), 1458))
moves.push(`tl.fromTo('#layer-overview', { scale: ${1458 / 2304}, x: 0, y: 0 },
  { scale: 0.74, x: -245, y: -115, duration: 5, ease: 'sine.inOut' }, 0.8)`)
caption(0, 6, 'TaskFlow runs background jobs, and gets them back when a worker dies')

// 2. Submitting a job
const curlSeconds = 6
const typed = at('curlSent') - at('curl')
scene(6, panel('layer-curl', play('curl', 6, curlSeconds, Math.max(0, typed - 3.4))))
const [, rowY] = boxes.submitted
scene(12, panel('layer-jobs', play('jobs', 12, 6)
  + frame('jobs', [500, rowY - 26, 1750, 84], 12.6, 0, '', 0)))
caption(6, 18, 'Submit a job over the REST API')

// 3. Retries, from the first attempt at the bottom to the third at the top
const zoom = 1.14
const bottom = Math.min(0, 820 - clips.retries.h * zoom)
const [second, first] = boxes.waits
const wait = ([x, y, w, h]) => [x, y, w, h + 38]
const [, thirdY] = boxes.attempt3
scene(18, panel('layer-retries', play('retries', 18, 8)
  + frame('retries', wait(first), 18.8, 21)
  + frame('retries', wait(second), 21, 23.2)
  + frame('retries', [504, thirdY, 335, 43], 23.6)))
moves.push(`tl.fromTo('#layer-retries', { scale: ${zoom}, x: 0, y: ${bottom} },
  { y: 0, duration: 2.6, ease: 'sine.inOut' }, 21)`)
scene(26, panel('layer-failed', play('failed', 26, 6)))
caption(18, 26, 'Failed jobs are retried after a growing delay')
caption(26, 32, 'Out of retries? See why, and try again')

// 4. The kill: browser and terminal, at the same moment of one recording
const killAt = at('kill') - at('workers')
scene(32, `<div class="pair">${panel('layer-workers', play('workers', 32, 10)
  + frame('workers', boxes.jobBefore, 32.6)
  + frame('workers', boxes.hostBefore, 32 + killAt - 1.6), 1040)}
  ${panel('layer-side', play('side', 32, 10), 736)}</div>`)

// 5. The recovery. What is sped up has the label for exactly as long.
const waited = 10 // how much of the clip scene 4 has shown
const untilDead = Math.max(at('dead'), at('expired')) - at('workers') + 0.2
const fast1 = (untilDead - waited) / SPEED
const deadAt = 42 + fast1
const jobAt = 49.5
scene(42, panel('layer-dead', play('workers', 42, fast1, waited, SPEED)
  + play('workers', deadAt, jobAt - deadAt, untilDead)
  + frame('workers', [boxes.hostDead[0], boxes.hostDead[1], 370, 31], deadAt + 0.2)))
const untilDone = at('completed') - at('jobPage') - 0.7 + 0.3
const fast2 = untilDone / SPEED
const doneAt = jobAt + fast2
scene(jobAt, panel('layer-job', play('job', jobAt, fast2, 0, SPEED)
  + play('job', doneAt, 60 - doneAt, untilDone)
  + frame('job', boxes.jobAfter, jobAt + 0.3, 0, 'The same job')
  + frame('job', boxes.ranOn, doneAt + 2.6, 0, `Not ${facts.killed}, the killed worker`)))
const down = -(boxes.ranOn[1] - clips.job.y - 40)
moves.push(`tl.fromTo('#layer-job', { y: 0 }, { y: ${down}, duration: 1.4, ease: 'sine.inOut' }, ${doneAt + 1.2})`)
caption(32, 42, 'Now we kill the worker, in the middle of the job')
caption(42, deadAt, 'The worker is gone, but nothing has noticed yet')
caption(deadAt, jobAt, '30 seconds of silence: the worker shows as dead, and the job’s lease has expired')
caption(jobAt, 60, 'The other worker runs it again', 'A job can run more than once, so handlers must be safe to repeat')
const labels = [[42, fast1], [jobAt, fast2]]

// 6. Measured speed, from docs/LOAD_TEST.md
scene(60, `<div class="numbers">
  <div><b>About 200</b>small jobs a second<br>8 workers, 8 queues</div>
  <div><b>About 95</b>small jobs a second<br>8 workers, 1 queue</div></div>
  <p class="print">Measured on 30 December 2026 on one laptop: Intel Core i5-1235U, 16 GB,<br>
  Windows 11 with Docker Desktop. Commit 5f7e82a. Other machines will differ.</p>`)

// 7. Where to find it
scene(70, `<div class="end"><svg viewBox="0 0 32 32" width="130" height="130"><rect width="32" height="32" rx="8" fill="#007A55"/>
  <path d="M8 10h9M8 16h5M8 22h9M17 10l6 6-6 6" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/></svg>
  <h1>TaskFlow</h1>${demo ? `<p>Live demo: ${demo}</p>` : ''}<p>github.com/umarjaved204/TaskFlow</p></div>`)

const LENGTH = 80
scenes.forEach(({ start }, index) => {
  const end = scenes[index + 1]?.start
  if (start) moves.push(`tl.set('#scene-${index}', { opacity: 1 }, ${start})`)
  if (end) moves.push(`tl.set('#scene-${index}', { opacity: 0 }, ${end})`)
})

writeFileSync(here(`${film}index.html`), `<!doctype html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=1920, height=1080" />
<script src="https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"></script>
<style>
@font-face { font-family: 'Inter Tight'; src: url('assets/fonts/inter-tight-latin-wght-normal.woff2'); font-weight: 100 900; }
@font-face { font-family: 'Inter'; src: url('assets/fonts/inter-latin-wght-normal.woff2'); font-weight: 100 900; }
* { margin: 0; padding: 0; box-sizing: border-box; }
html, body { width: 1920px; height: 1080px; overflow: hidden; background: #022c22; }
#root { position: relative; width: 1920px; height: 1080px; overflow: hidden; background: #022c22; color: #fff; font: 32px Inter; }
.scene { position: absolute; inset: 0; padding-top: 50px; display: flex; flex-direction: column; align-items: center; opacity: 0; }
#scene-0 { opacity: 1; }
.pair { display: flex; gap: 24px; }
.panel { position: relative; height: 820px; border-radius: 16px; overflow: hidden; background: #fff; flex: none; }
#layer-curl, #layer-side { background: #001813; } /* the terminal's, as it is in the clips */
.layer { position: absolute; left: 0; top: 0; width: 100%; height: 100%; transform-origin: 0 0; }
.layer video { position: absolute; left: 0; top: 0; }
.frame { position: absolute; border: 5px solid #00bc7d; border-radius: 12px; opacity: 0; }
.frame span { position: absolute; left: calc(100% + 16px); top: 50%; translate: 0 -50%; white-space: nowrap; background: #007a55; color: #fff; font: 600 30px Inter; padding: 8px 18px; border-radius: 99px; }
.caption { position: absolute; left: 60px; top: 870px; width: 1800px; height: 210px; display: flex; flex-direction: column; justify-content: center; align-items: center; gap: 12px; padding-bottom: 14px; text-align: center; }
.caption b { font: 600 54px/1.12 'Inter Tight'; letter-spacing: -0.01em; text-wrap: balance; }
.caption span { font-size: 36px; color: #d2f2e7; }
.speed { position: absolute; top: 775px; right: 90px; background: #022c22; font: 600 44px 'Inter Tight'; padding: 14px 28px; border-radius: 99px; z-index: 5; }
.numbers { display: flex; gap: 160px; margin-top: 190px; font-size: 46px; line-height: 1.4; color: #d2f2e7; }
.numbers b { display: block; font: 600 150px/1.15 'Inter Tight'; color: #fff; }
.print { position: absolute; bottom: 110px; font-size: 40px; line-height: 1.45; text-align: center; color: #d2f2e7; }
.end { margin: auto; text-align: center; font-size: 52px; line-height: 1.7; }
.end h1 { font: 600 120px/1.3 'Inter Tight'; }
</style>
</head>
<body>
<div id="root" data-composition-id="main" data-start="0" data-duration="${LENGTH}" data-fps="30" data-width="1920" data-height="1080">
${scenes.map(({ content }, index) => `<div class="scene" id="scene-${index}">${content}</div>`).join('\n')}
${captions.map(({ start, end, text, more }, index) => `<div id="caption-${index}" class="caption clip" data-start="${start}" data-duration="${end - start}" data-track-index="2"><b>${text}</b>${more && `<span>${more}</span>`}</div>`).join('\n')}
${labels.map(([start, seconds], index) => `<div id="speed-${index}" class="speed clip" data-start="${start}" data-duration="${seconds}" data-track-index="3">${SPEED}× speed</div>`).join('\n')}
</div>
<script>
const tl = gsap.timeline({ paused: true });
${moves.join('\n')}
window.__timelines = window.__timelines || {};
window.__timelines['main'] = tl;
</script>
</body>
</html>
`)
console.log(JSON.stringify({ deadAt, jobAt, doneAt, killAt, typed, fast1, fast2 }, null, 1))
