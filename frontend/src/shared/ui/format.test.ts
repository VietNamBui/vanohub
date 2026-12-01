import { describe, expect, it } from 'vitest'
import { formatNumber } from './format'

describe('formatNumber', () => {
  it('formats finite numbers using vi-VN locale', () => {
    expect(formatNumber(0)).toBe('0')
    expect(formatNumber(1234)).toBe((1234).toLocaleString('vi-VN'))
  })

  it('returns placeholder for null, undefined, and non-finite numbers', () => {
    expect(formatNumber(null)).toBe('—')
    expect(formatNumber(undefined)).toBe('—')
    expect(formatNumber(Number.NaN)).toBe('—')
    expect(formatNumber(Number.POSITIVE_INFINITY)).toBe('—')
  })
})
