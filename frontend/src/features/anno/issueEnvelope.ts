const ISSUE_PREFIX_RE = /^\[([A-Z0-9_-]+)\](?:\[(critical|major|minor)\])?(?:\[REF:[^\]\r\n]+\])?\s*/i
const ISSUE_FRAMES_RE = /\s*\[FRAMES:(\d+)-(\d+)\]/
const ISSUE_PARAMS_RE = /\s*\[PARAMS:[^\]\r\n]+\]/g

export interface ParsedIssueEnvelopeDisplay {
  code: string | null
  severity: string | null
  frameSpan: string | null
  text: string
}

export function parseIssueEnvelopeDisplay(raw: string): ParsedIssueEnvelopeDisplay {
  const trimmed = (raw || '').trim()
  if (!trimmed) return { code: null, severity: null, frameSpan: null, text: '' }
  const match = ISSUE_PREFIX_RE.exec(trimmed)
  let code: string | null = null
  let severity: string | null = null
  let rest = trimmed
  if (match) {
    code = match[1].toUpperCase()
    severity = match[2] ? match[2].toLowerCase() : null
    rest = trimmed.slice(match[0].length)
  }
  let frameSpan: string | null = null
  const framesMatch = ISSUE_FRAMES_RE.exec(rest)
  if (framesMatch) {
    frameSpan =
      framesMatch[1] === framesMatch[2] ? `frame ${framesMatch[1]}` : `frame ${framesMatch[1]}–${framesMatch[2]}`
    rest = rest.replace(framesMatch[0], '')
  }
  const text = rest
    .replace(ISSUE_PARAMS_RE, '')
    .replace(/\s{2,}/g, ' ')
    .trim()
  return { code, severity, frameSpan, text }
}
