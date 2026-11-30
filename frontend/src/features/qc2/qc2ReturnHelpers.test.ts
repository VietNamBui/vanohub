import { describe, expect, it } from 'vitest'
import type { ErrorCategory, JobIssue } from '../quality/types'
import {
  buildInitialQc2ReturnRows,
  buildQc2RejectErrors,
  createBlankQc2ReturnRow,
  patchCategoryOnRow,
  patchSeverityOnRow,
  type Qc2ReturnErrorRow,
} from './qc2ReturnHelpers'

const CATEGORIES: ErrorCategory[] = [
  {
    id: 1,
    code: 'EXI-MISS',
    primary_category: 'E1',
    name: 'Thiếu đối tượng',
    description: '',
    severity: 'critical',
    applies_to: 'both',
    is_active: true,
  },
  {
    id: 2,
    code: 'CLS-WRONG',
    primary_category: 'E2',
    name: 'Sai nhãn lớp',
    description: '',
    severity: 'major',
    applies_to: 'qc2',
    is_active: true,
  },
]

function makeIssue(overrides: Partial<JobIssue> = {}): JobIssue {
  return {
    id: 101,
    job: 10,
    job_name: 'Job #10',
    cvat_issue_id: 2048,
    first_comment_id: 1,
    defect_code: 'EXI-MISS',
    primary_category: 'E1',
    severity: 'critical',
    source: 'manual',
    is_clarification: false,
    frame_number: 20,
    frame_start: null,
    frame_end: null,
    track_id: null,
    shape_id: null,
    position: [0, 0],
    message: 'Thiếu xe tải phía trước',
    author: { id: 5, username: 'qc2', full_name: 'QC Two' },
    author_cvat_id: 50,
    author_stage: 'qc2',
    authority_status: 'valid',
    status: 'open',
    cvat_resolved: false,
    cvat_last_comment_id: 1,
    cvat_synced_at: '2026-11-30T00:00:00Z',
    source_missing: false,
    tampered: false,
    tamper_reason: '',
    cvat_reopen_drift: false,
    is_disputed: false,
    dispute_reason: '',
    ruling_label: '',
    ruling_attributes: {},
    ruling_note: '',
    ruled_by: null,
    ruled_at: null,
    created_at: '2026-11-30T00:00:00Z',
    updated_at: '2026-11-30T00:00:00Z',
    ...overrides,
  }
}

function makeRow(overrides: Partial<Qc2ReturnErrorRow> = {}): Qc2ReturnErrorRow {
  return {
    key: 1,
    job_issue: null,
    cvat_issue_id: null,
    bound_object_locked: false,
    missing_object_locked: false,
    category: 2,
    severity: 'major',
    severity_manual: false,
    verdict: 'fail',
    is_missing_object: false,
    frame_number: '20',
    cvat_object_id: '',
    location: '',
    description: '',
    ...overrides,
  }
}

describe('buildInitialQc2ReturnRows', () => {
  it('prefills from JobIssue including EXI-MISS missing-object and bound track_id locking', () => {
    const missingIssue = makeIssue({
      id: 101,
      cvat_issue_id: 2048,
      defect_code: 'EXI-MISS',
      primary_category: 'E1',
      severity: 'critical',
      frame_number: 10,
      track_id: null,
      shape_id: null,
      message: 'Thiếu cuboid xe máy',
    })
    const boundIssue = makeIssue({
      id: 102,
      cvat_issue_id: 2049,
      defect_code: 'CLS-WRONG',
      primary_category: 'E2',
      severity: 'major',
      frame_number: 20,
      track_id: 42,
      shape_id: null,
      message: 'Nhầm xe tải sang xe bus',
    })

    const rows = buildInitialQc2ReturnRows(
      {
        frames: [10, 20, 30],
        frame_marks: {
          '30': { state: 'error', category: 2, category_name: 'Sai nhãn lớp', note: 'Ignored when issues exist' },
        },
      },
      CATEGORIES,
      [missingIssue, boundIssue],
    )

    expect(rows).toHaveLength(2)
    expect(rows[0]).toMatchObject({
      job_issue: 101,
      cvat_issue_id: 2048,
      category: 1,
      severity: 'critical',
      verdict: 'fail',
      is_missing_object: true,
      bound_object_locked: false,
      missing_object_locked: true,
      severity_manual: true,
      frame_number: '10',
      cvat_object_id: '',
      description: 'Thiếu cuboid xe máy',
    })
    expect(rows[1]).toMatchObject({
      job_issue: 102,
      cvat_issue_id: 2049,
      category: 2,
      severity: 'major',
      verdict: 'fail',
      is_missing_object: false,
      bound_object_locked: true,
      frame_number: '20',
      cvat_object_id: '42',
      location: 'Frame 20 · #42',
      description: 'Nhầm xe tải sang xe bus',
    })
  })

  it('falls back to error frame_marks filtered to valid sample.frames', () => {
    const rows = buildInitialQc2ReturnRows(
      {
        frames: [10, 20, 30],
        frame_marks: {
          '10': { state: 'ok', category: 1, category_name: 'OK', note: 'Đạt' },
          '20': { state: 'error', category: 2, category_name: 'Sai nhãn lớp', note: 'Lệch hướng hộp' },
          '99': { state: 'error', category: 1, category_name: 'Ngoài mẫu', note: 'Frame không thuộc mẫu' },
          bad: { state: 'error', category: 1, category_name: 'Invalid', note: 'Không phải số' },
        },
      },
      CATEGORIES,
      [],
    )

    expect(rows).toHaveLength(1)
    expect(rows[0]).toMatchObject({
      job_issue: null,
      cvat_issue_id: null,
      bound_object_locked: false,
      category: 2,
      verdict: 'fail',
      is_missing_object: false,
      frame_number: '20',
      cvat_object_id: '',
      location: '#20',
      description: 'Lệch hướng hộp',
    })
  })

  it('falls back to 1 blank row seeded with sample.frames[0] when no issues or valid error marks exist', () => {
    const rows = buildInitialQc2ReturnRows(
      {
        frames: [15, 25],
        frame_marks: {
          '15': { state: 'ok', category: null, category_name: null, note: '' },
          '99': { state: 'error', category: 2, category_name: 'Ngoài mẫu', note: 'Filtered out' },
        },
      },
      CATEGORIES,
      [],
    )

    expect(rows).toHaveLength(1)
    expect(rows[0]).toMatchObject({
      key: 1,
      job_issue: null,
      cvat_issue_id: null,
      bound_object_locked: false,
      category: null,
      severity: null,
      verdict: 'fail',
      is_missing_object: false,
      frame_number: '15',
      cvat_object_id: '',
      location: '',
      description: '',
    })

    const noFramesRows = buildInitialQc2ReturnRows({ frames: [], frame_marks: {} }, CATEGORIES, [])
    expect(noFramesRows).toHaveLength(1)
    expect(noFramesRows[0].frame_number).toBe('')
  })
})

describe('buildQc2RejectErrors', () => {
  it('succeeds with valid frame_number in sample.frames, verdict=edge, cvat_object_id, and job_issue', () => {
    const res = buildQc2RejectErrors(
      [
        makeRow({
          category: 2,
          job_issue: 102,
          severity: 'major',
          verdict: 'edge',
          is_missing_object: false,
          frame_number: '20',
          cvat_object_id: '42',
          location: '',
          description: '',
        }),
      ],
      [10, 20, 30],
      '  Cận biên ở làn giữa  ',
    )

    expect(res).toEqual({
      valid: true,
      message: null,
      errors: [
        {
          category: 2,
          job_issue: 102,
          severity: 'major',
          verdict: 'edge',
          is_missing_object: false,
          frame_number: 20,
          cvat_object_id: 42,
          location: 'Frame 20 · #42',
          description: 'Cận biên ở làn giữa',
        },
      ],
    })
  })

  it('forces verdict=fail and cvat_object_id=null when is_missing_object=true', () => {
    const res = buildQc2RejectErrors(
      [
        makeRow({
          category: 1,
          severity: 'critical',
          verdict: 'edge',
          is_missing_object: true,
          bound_object_locked: false,
          frame_number: '10',
          cvat_object_id: '99',
          description: 'Thiếu xe con',
        }),
      ],
      [10, 20],
      'Lý do chung',
    )

    expect(res).toEqual({
      valid: true,
      message: null,
      errors: [
        {
          category: 1,
          severity: 'critical',
          verdict: 'fail',
          is_missing_object: true,
          frame_number: 10,
          cvat_object_id: null,
          location: '#10',
          description: 'Thiếu xe con',
        },
      ],
    })
  })

  it('rejects missing category, out-of-sample frame_number, non-empty frame_number when sampleFrames=[], and invalid cvat_object_id', () => {
    expect(buildQc2RejectErrors([makeRow({ category: null })], [10, 20], 'Note')).toEqual({
      valid: false,
      errors: [],
      message: expect.stringContaining('danh mục lỗi'),
    })

    expect(buildQc2RejectErrors([makeRow({ frame_number: '99' })], [10, 20], 'Note')).toEqual({
      valid: false,
      errors: [],
      message: expect.stringContaining('frame mẫu QC2'),
    })

    expect(buildQc2RejectErrors([makeRow({ frame_number: '10' })], [], 'Note')).toEqual({
      valid: false,
      errors: [],
      message: expect.stringContaining('không được gắn số frame'),
    })

    const emptySampleWithoutFrame = buildQc2RejectErrors([makeRow({ frame_number: '' })], [], 'Note')
    expect(emptySampleWithoutFrame).toEqual({
      valid: true,
      message: null,
      errors: [expect.objectContaining({ frame_number: null })],
    })

    expect(buildQc2RejectErrors([makeRow({ cvat_object_id: '0' })], [10, 20], 'Note')).toEqual({
      valid: false,
      errors: [],
      message: expect.stringContaining('CVAT Object ID'),
    })

    expect(buildQc2RejectErrors([makeRow({ cvat_object_id: 'abc' })], [10, 20], 'Note')).toEqual({
      valid: false,
      errors: [],
      message: expect.stringContaining('CVAT Object ID'),
    })
  })

  it('tracks category-derived vs manual severity and locks EXI-MISS missing_object rows', () => {
    let row = createBlankQc2ReturnRow(1, [10, 20])
    row = { ...row, ...patchCategoryOnRow(row, 1, CATEGORIES) }
    expect(row.category).toBe(1)
    expect(row.severity).toBe('critical')
    expect(row.severity_manual).toBe(false)

    // Switching category while severity was auto-filled adopts the new category severity.
    row = { ...row, ...patchCategoryOnRow(row, 2, CATEGORIES) }
    expect(row.category).toBe(2)
    expect(row.severity).toBe('major')

    // Explicitly selecting a severity preserves it across category switches until cleared.
    row = { ...row, ...patchSeverityOnRow('minor') }
    expect(row.severity_manual).toBe(true)
    row = { ...row, ...patchCategoryOnRow(row, 1, CATEGORIES) }
    expect(row.severity).toBe('minor')

    row = { ...row, ...patchSeverityOnRow(null) }
    expect(row.severity_manual).toBe(false)
    row = { ...row, ...patchCategoryOnRow(row, 1, CATEGORIES) }
    expect(row.severity).toBe('critical')

    const lockedMiss = buildQc2RejectErrors(
      [
        makeRow({
          job_issue: 101,
          category: 1,
          severity: 'critical',
          missing_object_locked: true,
          is_missing_object: false,
          verdict: 'edge',
          cvat_object_id: '55',
          frame_number: '10',
        }),
      ],
      [10, 20],
      'EXI-MISS',
    )
    expect(lockedMiss).toEqual({
      valid: true,
      message: null,
      errors: [
        expect.objectContaining({
          job_issue: 101,
          is_missing_object: true,
          verdict: 'fail',
          cvat_object_id: null,
        }),
      ],
    })
  })
})
