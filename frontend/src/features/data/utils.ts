import type { Job } from '../jobs/types'

/** Những người đã / đang phụ trách job: Anno → QC1 → QC2. */
export function jobPeople(job: Job) {
  return [job.annotator?.full_name, job.qc1_reviewer?.full_name, job.qc2?.auditor?.full_name].filter(
    Boolean,
  ) as string[]
}

export const PRIORITY_LABEL = { low: 'Thấp', normal: 'Thường', high: 'Cao' } as const

/** Như jobPeople nhưng kèm tài khoản và vị trí trong job (cho thẻ thông tin khi rê chuột). */
export function jobPeopleWithRoles(job: Job) {
  const rows: { user: NonNullable<Job['annotator']>; role: 'Anno' | 'QC1' | 'QC2' }[] = []
  if (job.annotator) rows.push({ user: job.annotator, role: 'Anno' })
  if (job.qc1_reviewer) rows.push({ user: job.qc1_reviewer, role: 'QC1' })
  if (job.qc2?.auditor) rows.push({ user: job.qc2.auditor, role: 'QC2' })
  return rows
}
