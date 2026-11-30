import { describe, expect, it } from 'vitest'
import { alertPath, isAlertRead, parsePersistedNotificationId, type Alert, type AlertKind } from './api'

const ALL_ALERT_KINDS: AlertKind[] = [
  'overdue',
  'due_soon',
  'rework',
  'ready',
  'audit',
  'audit_fail',
  'overload',
  'new_task',
  'cvat_unlinked',
  'assigned',
  'review_needed',
  'escalated',
  'deadline',
  'dispute',
  'qc_pass',
  'announcement',
]

function makeAlert(kind: AlertKind, link: Alert['link']): Alert {
  return {
    key: `k:${kind}`,
    kind,
    title: 'Test',
    subtitle: 'Sub',
    at: '2026-11-30T00:00:00Z',
    link,
  }
}

describe('AlertsBell alertPath routing', () => {
  it('routes every link type to a valid non-undefined project path', () => {
    expect(alertPath(makeAlert('overdue', { type: 'job', id: 12, task: 4 }))).toBe('data/jobs?task=4&job=12')
    expect(alertPath(makeAlert('escalated', { type: 'job', id: 12 }))).toBe('data/jobs?job=12')
    expect(alertPath(makeAlert('ready', { type: 'deliver', id: 4 }))).toBe('delivery')
    expect(alertPath(makeAlert('new_task', { type: 'task', id: 7 }))).toBe('data/jobs?task=7')
    expect(alertPath(makeAlert('review_needed', { type: 'tasks' }))).toBe('data/tasks')
    expect(alertPath(makeAlert('audit', { type: 'audit', id: 9 }))).toBe('quality/audits/9')
    expect(alertPath(makeAlert('assigned', { type: 'my_job', id: 3 }))).toBe('anno/jobs?job=3')
    expect(alertPath(makeAlert('review_needed', { type: 'qc1_job', id: 5 }))).toBe('qc1/queue?job=5')
    expect(alertPath(makeAlert('assigned', { type: 'qc2_audit', id: 8, sample: 2 }))).toBe('qc2/audits/8?sample=2')
    expect(alertPath(makeAlert('assigned', { type: 'qc2_audits' }))).toBe('qc2/audits')
    expect(alertPath(makeAlert('deadline', { type: 'dashboard' }))).toBe('dashboard')
  })

  it('covers all backend alert & UserNotification categories in AlertKind', () => {
    expect(ALL_ALERT_KINDS).toHaveLength(16)
    for (const kind of ALL_ALERT_KINDS) {
      const path = alertPath(makeAlert(kind, { type: 'dashboard' }))
      expect(path).toBeTruthy()
      expect(path).not.toContain('undefined')
    }
  })

  it('parses persisted notification IDs and reconciles DB is_read with localStorage fallback', () => {
    expect(parsePersistedNotificationId('notif:42')).toBe(42)
    expect(parsePersistedNotificationId('overdue:1')).toBeNull()
    expect(parsePersistedNotificationId('notif:abc')).toBeNull()

    const empty = new Set<string>()
    expect(isAlertRead({ key: 'notif:42', is_read: true }, empty)).toBe(true)
    expect(isAlertRead({ key: 'notif:42', is_read: false }, empty)).toBe(false)
    expect(isAlertRead({ key: 'notif:42', is_read: false }, new Set(['notif:42']))).toBe(true)
    expect(isAlertRead({ key: 'overdue:1' }, empty)).toBe(false)
    expect(isAlertRead({ key: 'overdue:1' }, new Set(['overdue:1']))).toBe(true)
  })
})
