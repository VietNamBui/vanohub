import type { JobIssue } from '../jobs/types'

const ISSUE_PREFIX_RE = /^\[([A-Z0-9_-]+)\](?:\[(critical|major|minor)\])?(?:\[REF:[^\]\r\n]+\])?\s*/i
const ISSUE_FRAMES_RE = /\s*\[FRAMES:(\d+)-(\d+)\]/
const ISSUE_PARAMS_RE = /\s*\[PARAMS:([^\]\r\n]+)\]/g

export type IssueSeverityLevel = 'critical' | 'major' | 'minor'

export interface ParsedIssueEnvelopeDisplay {
  code: string | null
  severity: string | null
  frameSpan: string | null
  text: string
}

export interface ResolvedIssueDisplay {
  code: string | null
  primaryCategory: string | null
  severity: IssueSeverityLevel | null
  isEdge: boolean
  frameSpan: string
  targetLabel: string | null
  text: string
}

function normalizeSeverity(value: string | null | undefined): IssueSeverityLevel | null {
  const norm = (value || '').trim().toLowerCase()
  if (norm === 'critical' || norm === 'major' || norm === 'minor') return norm
  return null
}

function hasEdgeVerdictParam(raw: string): boolean {
  const matches = (raw || '').matchAll(ISSUE_PARAMS_RE)
  for (const m of matches) {
    const tokens = (m[1] || '').split(/[;&]/)
    for (const token of tokens) {
      const idx = token.indexOf('=')
      if (idx === -1) continue
      const k = token.slice(0, idx).trim().toLowerCase()
      const v = token
        .slice(idx + 1)
        .trim()
        .toLowerCase()
      if (k === 'verdict' && v === 'edge') return true
    }
  }
  return false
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

/** Ưu tiên metadata đã bóc tách ở backend (mã lỗi, nhóm E1–E6, mức độ, khung frame, Track/Shape 3D), fallback regex. */
export function resolveIssueDisplay(issue: JobIssue): ResolvedIssueDisplay {
  const parsed = parseIssueEnvelopeDisplay(issue.message)
  const code = issue.defect_code?.trim() ? issue.defect_code.trim().toUpperCase() : parsed.code
  const primaryCategory = issue.primary_category?.trim() ? issue.primary_category.trim().toUpperCase() : null
  const severity = normalizeSeverity(issue.severity) ?? normalizeSeverity(parsed.severity)
  const isEdge = hasEdgeVerdictParam(issue.message)

  let frameSpan: string
  if (typeof issue.frame_start === 'number' && typeof issue.frame_end === 'number') {
    frameSpan =
      issue.frame_start === issue.frame_end
        ? `frame ${issue.frame_start}`
        : `frame ${issue.frame_start}–${issue.frame_end}`
  } else {
    frameSpan = parsed.frameSpan ?? `frame ${issue.frame}`
  }

  let targetLabel: string | null = null
  if (typeof issue.track_id === 'number') {
    targetLabel = `Track #${issue.track_id}`
  } else if (typeof issue.shape_id === 'number') {
    targetLabel = `Shape #${issue.shape_id}`
  }

  return {
    code,
    primaryCategory,
    severity,
    isEdge,
    frameSpan,
    targetLabel,
    text: parsed.text,
  }
}
