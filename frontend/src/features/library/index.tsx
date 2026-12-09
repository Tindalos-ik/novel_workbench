import type { ModuleProps } from '../../shared/workbench'
import { Details } from './details'
import { isLibrary } from './model'
import { Sidebar } from './sidebar'
import './library.css'

export function LibrarySidebar(props: ModuleProps) {
  const { collection, project } = props
  return isLibrary(collection) ? <Sidebar key={`${project.id}:${collection}`} {...props} collection={collection} /> : null
}

export function LibraryDetails(props: ModuleProps) {
  const { active, collection, project } = props
  return active && isLibrary(collection) ? <Details key={`${project.id}:${collection}:${active.id}`} {...props} resource={active} /> : null
}
