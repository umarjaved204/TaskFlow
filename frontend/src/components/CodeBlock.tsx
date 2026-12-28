import { useMemo, useState } from 'react'
import { Button } from './Button'

const PREVIEW_LENGTH = 10_000
const MAX_INDENTED_LENGTH = 1_000_000
/** Pieces of whole lines, each of 10,000 characters or a little more. */
const PIECES = /[^]{1,10000}.*\n?/g

// shortcut: JavaScript rounds whole numbers above 2^53, so a payload with such numbers shows them
// slightly wrong. Parse answers with JSON.rawJSON once every supported browser has it.
function format(value: unknown): string {
  const indented = JSON.stringify(value, null, 2)
  // Indenting can make deeply nested values many times larger.
  return indented.length > MAX_INDENTED_LENGTH ? JSON.stringify(value) : indented
}

/** Any JSON value, as plain text. A long one is cut until all of it is asked for. */
export function CodeBlock({ label, value }: { label: string; value: unknown }) {
  const text = useMemo(() => format(value), [value])
  const [all, setAll] = useState(false)
  const cut = !all && text.length > PREVIEW_LENGTH
  return (
    <>
      <pre
        tabIndex={0}
        role="region"
        aria-label={label}
        className="max-h-96 overflow-auto rounded-input bg-surface-muted p-4 font-mono text-code break-words whitespace-pre-wrap"
      >
        {cut
          ? `${text.slice(0, PREVIEW_LENGTH)}…`
          : text.match(PIECES)?.map((piece, index) => (
              // The browser skips the pieces out of sight. All at once would freeze the page.
              <span key={index} className="block [contain-intrinsic-size:auto_20000px] [content-visibility:auto]">
                {piece}
              </span>
            ))}
      </pre>
      {cut && (
        <Button variant="secondary" className="mt-3" onClick={() => setAll(true)}>
          Show all {Math.round(text.length / 1000).toLocaleString()} thousand characters
        </Button>
      )}
    </>
  )
}
