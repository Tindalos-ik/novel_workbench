import { BookOpen, Bot, Boxes, Clapperboard, Compass, GitBranch, Hourglass, UsersRound, Workflow } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import type { ComponentType } from 'react'
import type { Collection, ModuleProps, Resource } from '../../shared/workbench'
import { ChapterDetails, ChaptersSidebar } from '../../features/chapters/Chapters'
import { OutlineDetails, OutlinesSidebar } from '../../features/outlines/Outlines'
import { LibraryDetails, LibrarySidebar } from '../../features/library'

export type ResourceModuleId = Exclude<Collection, 'volumes'>
export type ModuleId = ResourceModuleId | 'agent' | 'workflows'
export const agentModule = { id: 'agent', label: 'Agent', icon: Bot } as const
export const workflowModule = { id: 'workflows', label: '工作流', icon: Workflow } as const
interface WorkbenchModule {
  id: ResourceModuleId; label: string; icon: LucideIcon; collections: Collection[]; split?: boolean
  Sidebar: ComponentType<ModuleProps & { wordsFor: (collection: Collection, resource: Resource) => number }>
  Details: ComponentType<ModuleProps>
}

function library(id: ResourceModuleId, label: string, icon: LucideIcon): WorkbenchModule {
  return { id, label, icon, collections: [id], split: true, Sidebar: LibrarySidebar, Details: LibraryDetails }
}

export const modules: WorkbenchModule[] = [
  { id: 'chapters', label: '章节', icon: BookOpen, collections: ['chapters', 'volumes'], Sidebar: ChaptersSidebar, Details: ChapterDetails },
  { id: 'outlines', label: '大纲', icon: GitBranch, collections: ['outlines', 'volumes', 'chapters'], Sidebar: OutlinesSidebar, Details: OutlineDetails },
  library('worldbuilding', '世界观', Compass), library('characters', '人物卡片', UsersRound),
  library('timelines', '时间线', Hourglass), library('foreshadowing', '伏笔', Clapperboard), library('corpus', '语料库', Boxes),
]

export const moduleFor = (collection: Collection) => collection === 'volumes' ? 'chapters' : collection
export const modulePath = (project: string, id: ModuleId = 'chapters') => '/workbench/' + encodeURIComponent(project) + '/' + id
