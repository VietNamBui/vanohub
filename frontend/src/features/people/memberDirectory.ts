import { useEffect, useState } from 'react'
import { listOrgMembers } from './api'
import type { OrgMember } from './types'

/**
 * Danh bạ nhân sự của organization, dùng chung cho các thẻ thông tin khi rê chuột vào avatar.
 * Tải MỘT lần cho mọi avatar trên trang (không gọi API theo từng avatar), giữ 60 giây.
 */
const TTL = 60_000
const cache = new Map<number, { at: number; promise: Promise<Map<number, OrgMember>> }>()

function load(orgId: number) {
  const hit = cache.get(orgId)
  if (hit && Date.now() - hit.at < TTL) return hit.promise
  const promise = listOrgMembers(orgId).then((rows) => new Map(rows.map((m) => [m.user.id, m])))
  promise.catch(() => cache.delete(orgId))
  cache.set(orgId, { at: Date.now(), promise })
  return promise
}

export function useMemberDirectory(orgId: number) {
  const [directory, setDirectory] = useState<Map<number, OrgMember> | null>(null)
  useEffect(() => {
    let alive = true
    load(orgId).then(
      (map) => alive && setDirectory(map),
      () => undefined,
    )
    return () => {
      alive = false
    }
  }, [orgId])
  return directory
}
