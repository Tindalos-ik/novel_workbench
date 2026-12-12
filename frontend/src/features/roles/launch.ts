import type { RoleDraft, RoleOverrides } from './api'

export type RoleLaunchSource = { roleId?: string; roleDraft?: RoleDraft; roleTest?: boolean }
export type RoleSessionSource = (
  | { roleId: string; roleDraft?: never; roleTest?: boolean }
  | { roleId?: never; roleDraft: RoleDraft; roleTest: true }
) & { roleOverrides?: RoleOverrides }
