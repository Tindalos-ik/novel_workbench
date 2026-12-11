export type Collection = 'volumes' | 'chapters' | 'outlines' | 'worldbuilding' | 'characters' | 'timelines' | 'foreshadowing' | 'corpus'

export interface Project {
  id: string
  path: string
  title: string
  author: string
  description: string
  created_at: string
  updated_at: string
  version: string
}

export interface Resource {
  id: string
  title: string
  kind: 'volume' | 'chapter' | 'outline' | 'category' | 'worldbuilding' | 'character' | 'timeline' | 'event' | 'foreshadowing' | 'corpus'
  parent_id: string | null
  order: number
  body: string
  meta: Record<string, unknown>
  tags: string[]
  path: string
  version: string
  created_at: string
  updated_at: string
  words: number
}

export interface ModuleProps {
  project: Project
  collection: Collection
  resources: Record<Collection, Resource[]>
  active: Resource | null
  open: (collection: Collection, id: string) => void
  create: (collection: Collection, data: Partial<Resource>) => Promise<Resource>
  update: (collection: Collection, id: string, data: Partial<Resource>) => Promise<Resource>
  remove: (collection: Collection, resource: Resource) => Promise<void>
}
