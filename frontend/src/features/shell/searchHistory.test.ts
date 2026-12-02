import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { addHistory, clearHistory, loadHistory, removeHistory } from './searchHistory'

function createMemoryStorage(): Storage {
  const store = new Map<string, string>()
  return {
    get length() {
      return store.size
    },
    clear: () => store.clear(),
    getItem: (key: string) => store.get(key) ?? null,
    key: (index: number) => Array.from(store.keys())[index] ?? null,
    removeItem: (key: string) => void store.delete(key),
    setItem: (key: string, value: string) => void store.set(key, value),
  }
}

const job = (n: number) => ({ kind: 'job' as const, label: `J-${n}`, path: `data/jobs?job=${n}` })

describe('searchHistory', () => {
  beforeEach(() => vi.stubGlobal('localStorage', createMemoryStorage()))
  afterEach(() => vi.unstubAllGlobals())

  it('puts the newest pick first and moves a re-opened item to the top without duplicating', () => {
    addHistory(1, 10, job(1))
    addHistory(1, 10, job(2))
    addHistory(1, 10, job(1))
    expect(loadHistory(1, 10).map((h) => h.label)).toEqual(['J-1', 'J-2'])
  })

  it('keeps at most 8 items', () => {
    for (let n = 1; n <= 10; n++) addHistory(1, 10, job(n))
    const items = loadHistory(1, 10)
    expect(items).toHaveLength(8)
    expect(items[0].label).toBe('J-10')
  })

  it('is separate per user and per organization', () => {
    addHistory(1, 10, job(1))
    expect(loadHistory(2, 10)).toEqual([])
    expect(loadHistory(1, 11)).toEqual([])
  })

  it('removes one item and clears all', () => {
    addHistory(1, 10, job(1))
    addHistory(1, 10, job(2))
    expect(removeHistory(1, 10, 'data/jobs?job=2').map((h) => h.label)).toEqual(['J-1'])
    expect(clearHistory(1, 10)).toEqual([])
    expect(loadHistory(1, 10)).toEqual([])
  })

  it('returns an empty history when storage is broken', () => {
    localStorage.setItem('vanohub.search.history.1.10', '{not json')
    expect(loadHistory(1, 10)).toEqual([])
  })
})
