import { buildRejectPrefillFromIssue } from '../quality/issueHelpers'
import type { ErrorCategory, ErrorInput, ErrorVerdict, JobIssue, Severity } from '../quality/types'
import type { Qc2Sample } from './api'

const PG_INT32_MAX = 2_147_483_647

export interface Qc2ReturnErrorRow {
  key: number
  job_issue: number | null
  cvat_issue_id: number | null
  bound_object_locked: boolean
  missing_object_locked: boolean
  category: number | null
  severity: Severity | null
  severity_manual: boolean
  verdict: ErrorVerdict
  is_missing_object: boolean
  frame_number: string
  cvat_object_id: string
  location: string
  description: string
}

export function parseOptionalPositiveInt(
  raw: string,
  min: number,
): { valid: boolean; value: number | null } {
  const trimmed = raw.trim()
  if (!trimmed) return { valid: true, value: null }
  if (!/^\d+$/.test(trimmed)) return { valid: false, value: null }
  const num = Number(trimmed)
  if (!Number.isSafeInteger(num) || num < min || num > PG_INT32_MAX) {
    return { valid: false, value: null }
  }
  return { valid: true, value: num }
}

export function createBlankQc2ReturnRow(key: number, sampleFrames: number[]): Qc2ReturnErrorRow {
  return {
    key,
    job_issue: null,
    cvat_issue_id: null,
    bound_object_locked: false,
    missing_object_locked: false,
    category: null,
    severity: null,
    severity_manual: false,
    verdict: 'fail',
    is_missing_object: false,
    frame_number: sampleFrames.length > 0 ? String(sampleFrames[0]) : '',
    cvat_object_id: '',
    location: '',
    description: '',
  }
}

export function patchCategoryOnRow(
  row: Pick<Qc2ReturnErrorRow, 'severity' | 'severity_manual'>,
  categoryId: number | null,
  categories: ErrorCategory[],
): Partial<Qc2ReturnErrorRow> {
  const cat = categories.find((c) => c.id === categoryId)
  return {
    category: categoryId,
    severity: row.severity_manual ? row.severity : (cat?.severity ?? null),
  }
}

export function patchSeverityOnRow(severity: Severity | null): Partial<Qc2ReturnErrorRow> {
  return {
    severity,
    severity_manual: severity !== null,
  }
}

export function createRowFromIssue(
  key: number,
  issue: JobIssue,
  categories: ErrorCategory[],
): Qc2ReturnErrorRow {
  const prefill = buildRejectPrefillFromIssue(issue, categories)
  const boundObjId = issue.track_id ?? issue.shape_id
  return {
    key,
    job_issue: prefill.job_issue,
    cvat_issue_id: prefill.cvat_issue_id,
    bound_object_locked: boundObjId != null,
    missing_object_locked: prefill.is_missing_object,
    category: prefill.category,
    severity: prefill.severity,
    severity_manual: true,
    verdict: prefill.verdict,
    is_missing_object: prefill.is_missing_object,
    frame_number: prefill.frame_number,
    cvat_object_id: prefill.cvat_object_id,
    location: prefill.location,
    description: prefill.description,
  }
}

export function buildInitialQc2ReturnRows(
  sample: Pick<Qc2Sample, 'frames' | 'frame_marks'>,
  categories: ErrorCategory[],
  initialIssues: JobIssue[],
): Qc2ReturnErrorRow[] {
  const rows: Qc2ReturnErrorRow[] = []
  let nextKey = 1

  for (const issue of initialIssues) {
    rows.push(createRowFromIssue(nextKey++, issue, categories))
  }

  if (rows.length > 0) {
    return rows
  }

  const allowedFrames = new Set(sample.frames)
  const marks = Object.entries(sample.frame_marks ?? {}).filter(([, mark]) => mark.state === 'error')
  for (const [frameStr, mark] of marks) {
    const parsedFrame = parseOptionalPositiveInt(frameStr, 0)
    const frameValid =
      parsedFrame.valid &&
      parsedFrame.value !== null &&
      (allowedFrames.size === 0 || allowedFrames.has(parsedFrame.value))
    if (!frameValid) continue
    rows.push({
      key: nextKey++,
      job_issue: null,
      cvat_issue_id: null,
      bound_object_locked: false,
      missing_object_locked: false,
      category: mark.category,
      severity: null,
      severity_manual: false,
      verdict: 'fail',
      is_missing_object: false,
      frame_number: sample.frames.length > 0 ? String(parsedFrame.value) : '',
      cvat_object_id: '',
      location: `#${parsedFrame.value}`,
      description: mark.note || '',
    })
  }

  if (rows.length === 0) {
    rows.push(createBlankQc2ReturnRow(1, sample.frames))
  }
  return rows
}

export function buildQc2RejectErrors(
  rows: Qc2ReturnErrorRow[],
  sampleFrames: number[],
  fallbackDescription: string,
): { valid: boolean; errors: ErrorInput[]; message: string | null } {
  if (rows.length === 0) {
    return { valid: false, errors: [], message: 'Cần ít nhất 1 lỗi hợp lệ trước khi trả về.' }
  }

  const allowedFrames = new Set(sampleFrames)
  const fallback = fallbackDescription.trim()
  const errors: ErrorInput[] = []

  for (let idx = 0; idx < rows.length; idx++) {
    const row = rows[idx]
    const label = `Lỗi ${idx + 1}`
    if (row.category == null) {
      return { valid: false, errors: [], message: `${label}: vui lòng chọn danh mục lỗi.` }
    }

    const frameParsed = parseOptionalPositiveInt(row.frame_number, 0)
    if (!frameParsed.valid) {
      return { valid: false, errors: [], message: `${label}: số frame không hợp lệ.` }
    }
    if (allowedFrames.size > 0) {
      if (frameParsed.value === null || !allowedFrames.has(frameParsed.value)) {
        return {
          valid: false,
          errors: [],
          message: `${label}: vui lòng chọn frame thuộc danh sách frame mẫu QC2.`,
        }
      }
    } else if (frameParsed.value !== null) {
      return {
        valid: false,
        errors: [],
        message: `${label}: mẫu này không có danh sách frame mẫu nên không được gắn số frame.`,
      }
    }

    const isMissing = row.missing_object_locked
      ? true
      : row.is_missing_object && !row.bound_object_locked
    const objParsed = isMissing
      ? { valid: true, value: null }
      : parseOptionalPositiveInt(row.cvat_object_id, 1)
    if (!objParsed.valid) {
      return { valid: false, errors: [], message: `${label}: CVAT Object ID phải là số nguyên ≥ 1.` }
    }

    const effectiveVerdict: ErrorVerdict = isMissing ? 'fail' : row.verdict
    const defaultLocation =
      frameParsed.value != null
        ? objParsed.value != null
          ? `Frame ${frameParsed.value} · #${objParsed.value}`
          : `#${frameParsed.value}`
        : ''
    const location = (row.location.trim() || defaultLocation).slice(0, 120)
    const description = row.description.trim() || fallback

    errors.push({
      category: row.category,
      ...(row.job_issue != null ? { job_issue: row.job_issue } : {}),
      ...(row.severity != null ? { severity: row.severity } : {}),
      verdict: effectiveVerdict,
      is_missing_object: isMissing,
      frame_number: frameParsed.value,
      cvat_object_id: objParsed.value,
      location,
      description,
    })
  }

  return { valid: true, errors, message: null }
}
