# TaskFlow design system

The source of truth for how the dashboard looks and behaves. Read it before changing the frontend. The visual starting point was [Upstash](https://styles.refero.design/style/e050061c-346d-44cc-92ba-6b22beb4a91f), with Vercel and Linear as further references. Adapt their approach, but never copy a logo or brand.

TaskFlow should feel like a mature tool for developers: precise, reliable, calm and dense with information, without clutter. Job states must be easy to tell apart.

The tokens below are in the `@theme` block of `frontend/src/index.css`. Use the role names there, not hex values.

## Colours

| Role | Value | Use |
|---|---|---|
| `text`, `brand` | `#022C22` (forest ink) | Primary text; the sign-in panel. Never pure black |
| `muted` | `#52525B` | Secondary text |
| `primary` | `#007A55` (pine) | Primary buttons and links. White on it has a contrast of 5.36:1 |
| `focus` | `#007A55` (pine) | Focus rings. Jade, `#10B981`, is too faint for this at 2.54:1 |
| `accent` | `#00BC7D` (emerald) | Decoration only, never behind white text (2.47:1) |
| `surface` | `#FFFFFF` | Main surface |
| `surface-muted` | `#F5F5F5` (paper) | Sidebar and secondary backgrounds |
| `selected` | `#D2F2E7` (mint mist) | The current item in the navigation |
| `border` | `#E5E7EB` (hairline) | Borders and dividers |

### States

Text on a badge uses the text colour. The brighter dot colour is for dots and charts only, because most of them are too faint for small text.

| Token | Used for | Text | Background | Dot |
|---|---|---|---|---|
| `success` | `completed`, `active` | `#166534` | `#E8F2EC` | `#15803D` |
| `running` | `running` | `#1D4ED8` | `#E9EFFD` | `#2563EB` |
| `warning` | `retrying`, `stopping`, `draining`, `paused` | `#92400E` | `#FBF1E6` | `#D97706` |
| `failed` | `failed`, `dead` | `#B91C1C` | `#FCE9E9` | `#DC2626` |
| `neutral` | `pending`, `queued`, `cancelled`, `released`, `stopped`, `disabled`, `expired`, `revoked` | `#52525B` | `#F1F1F2` | `#71717A` |
| `scheduled` | `scheduled` | `#6D28D9` | `#F2EBFD` | `#7C3AED` |

- A state always has readable text and an icon, never colour alone. States that share a colour have different icons.
- Never use a brand colour for a state, and do not make every badge green.

## Type

- **Inter Tight**, 600: headings and large figures
- **Inter**, 400 to 600: everything else
- **JetBrains Mono**, 400 to 500: code and IDs

The fonts are served with the dashboard. Its content security policy allows no other source.

| Token | Size | Use |
|---|---|---|
| `text-hero` | 56px | Marketing pages only |
| `text-page` | 30px | Page title |
| `text-section` | 22px | Section title |
| `text-card` | 16px | Card title |
| `text-body` | 14px | Body |
| `text-small` | 13px | Secondary text |
| `text-label` | 12px | Labels |
| `text-code` | 13px | Code and IDs |

Use tabular numerals for metrics, durations, times and columns of numbers.

## Space and shape

- Steps of 4, 8, 12, 16, 24, 32, 48 and 64px. Tailwind's default scale covers them.
- Radius: 6px for small controls, 8px for inputs, 12px for dialogs, 16px for cards. Buttons and badges are pills. Cards and tables are not.
- Separate surfaces with 1px borders. The only shadow is `shadow-subtle`, on buttons.
- Do not put everything in a card.

## Layout

| Width | Navigation | Content |
|---|---|---|
| Desktop, from 1024px | 248px sidebar | Several columns |
| Tablet, from 768px | 72px sidebar with icons only | Fewer columns; wide tables scroll sideways |
| Phone | A drawer | One column; tables keep their essential columns, and the rest is in the row's details |

The header is 64px high, with breadcrumbs, the application picker and sign-out. Content is at most 1440px wide, with 16px of padding on phones, 24px on tablets and 32px on desktops.

- **All applications:** Overview, Analytics, Workers, Applications, Audit log
- **One application:** Jobs, Failed jobs, Queues, Schedules. Its ID is in the address
- **The picker** starts with the application used last, or else the first by name. Disabled applications can be chosen and are marked.

## Screens

There are ten, plus sign-in: Overview, Jobs, Job, Failed jobs, Queues, Schedules, Workers, Analytics, Applications (with API keys) and Audit log. Never show something that the API does not support.

A visitor of the [demo](docs/DEVELOPMENT.md#demo-sessions) sees all of them but the audit log and the API keys. A note on every screen says that it is read-only, and nothing that would change something is shown, not even disabled.

## Components

Reuse these before writing a new one.

- **Button** (`Button.tsx`): `primary`, `secondary`, `ghost` and `danger`. 40px high, or 44px square with only an icon
- **Field** (`Field.tsx`): a label, an input, an optional hint and its error
- **ConfirmDialog** (`ConfirmDialog.tsx`): says what will happen, and focuses Cancel first. Use `danger` if the action stops or deletes something
- **FormDialog** (`FormDialog.tsx`): a short form. It puts the API's validation messages beside their fields
- **Dialog** (`Dialog.tsx`): the frame of ConfirmDialog and FormDialog
- **IconAction** (`IconAction.tsx`): an action in a table row. Its label names the action and the row
- **Loaded** (`states.tsx`): wraps everything that comes from the API. It shows loading, errors, and data that is out of date
- **EmptyState** (`states.tsx`): says what is missing and what to do next
- **PageHeader** (`PageHeader.tsx`): the page's title, also for the browser tab
- **StatusBadge** (`StatusBadge.tsx`): a small pill with the state's icon and text. Add new states there
- **DataTable** (`DataTable.tsx`): rows of 48px with thin dividers, IDs in monospace, numbers aligned right and in tabular numerals. The header sticks from 1280px; below that, a wide table scrolls sideways. Mark columns that phones leave out as `wide`, and the actions as `pinned`, so that they stay in sight and are left out in the demo. Lists are newest first and paged with Newer and Older: `useView`, `PageRows` and `Pager` (`Pager.tsx`)
- **StatTile** (`StatTile.tsx`): one large number with a label and a line that explains it. Use it inside a `<dl>`
- **Chart** (`Chart.tsx`): columns over time, stacked for parts of a whole. Its colours are the dot colours of the states, and there is one axis. Pointing at a column shows its numbers in the legend. It always comes with a table of the same numbers, which is what keyboards and screen readers use
- **CodeBlock** (`CodeBlock.tsx`): any JSON value as plain text, cut if it is long
- **Select** (`Select.tsx`): a label and a list of choices
- **Time** (`Time.tsx`): a date and time in the browser's timezone. For lengths of time, use `duration` or `seconds` from `format.ts`, and `formatTimeIn` for another timezone

## Motion

Transitions take 150 to 200ms. Nothing moves all the time, except a loading skeleton. With reduced motion, nothing moves.

## Accessibility

- Text has a contrast of at least 4.5:1. Focus is always visible.
- Everything works by keyboard. Dialogs keep the focus inside, close on Escape and give the focus back.
- Use semantic HTML, and a label for every input.
- An error is never shown by colour alone.

## Themes

Light only for now. A dark theme would replace the tokens with its own set, not invert them.

## Before you finish a screen

1. Check it at desktop, tablet and phone width.
2. Check its loading, empty, error and out-of-date states.
3. Use it with only the keyboard.
