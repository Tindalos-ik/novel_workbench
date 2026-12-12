import { providerName } from '../agent/api'
import type { RoleSnapshot } from './api'
import { collectionNames, formats, refKey } from './model'
import { RoleIcon } from './RoleSelector'
import './roles.css'

const sourceNames: Record<string, string> = {
  default: 'Provider 默认', native: 'Provider 原生', provider: 'Provider', global: '工作台默认', workbench: '工作台默认', project: '项目默认',
  role: '角色配置', override: '本次覆盖', session: '会话配置', task: '任务覆盖', test: '测试权限', roleTest: '测试权限',
  'provider-default': 'Provider 默认', 'provider-choice': '明确选择', 'workbench-default': '工作台默认', 'project-default': '项目默认',
  'role+override': '角色及本次覆盖', 'rules+task': '资源规则及任务引用', rules: '角色资源规则', unset: '未设置',
}
const skillStates: Record<RoleSnapshot['skills'][number]['status'], string> = {
  available: '可用', missing: '未找到', disabled: '已停用', incompatible: '与 Provider 不兼容', unreadable: '无法安全读取', unresolved: '未检查',
}

export function RoleSnapshotView({ snapshot, preview = false }: { snapshot: RoleSnapshot; preview?: boolean }) {
  const { role, effective, sources, resourceDetails, resources, errors, warnings } = snapshot
  return <article className="role-snapshot role-stack" aria-label={preview ? '角色配置预览' : '角色配置快照'}>
    <header className="role-identity"><RoleIcon role={role} /><div><strong>{role.name}</strong>
      {snapshot.roleTest ? <p>角色测试 · {snapshot.draft ? '未保存草稿' : '已保存角色'}</p> : snapshot.draft && <p>未保存草稿</p>}</div></header>
    {errors.length > 0 && <section className="role-issues" role="alert"><strong>无法运行</strong><ul>{errors.map((issue, index) => <li key={index}>{issue}</li>)}</ul></section>}
    {snapshot.roleTest && snapshot.provider && effective.sandbox !== 'read-only' &&
      <p className="role-warning">测试可能写入文件；请留意原生权限审批。</p>}
    {snapshot.provider && role.provider && snapshot.provider !== role.provider && Object.keys(role.config).length > 0 &&
      <p className="role-warning">切换 Provider 后不继承 {providerName(role.provider)} 的原生配置。</p>}
    <dl className="role-values">
      <dt>Provider</dt><dd>{snapshot.provider ? providerName(snapshot.provider) : '未确定'}{sources.provider && <small>{sourceNames[sources.provider] ?? sources.provider}</small>}</dd>
      {Object.entries(effective).map(([key, value]) => <div className="role-value" key={key}><dt>{key}</dt><dd>{String(value)}{sources[key] && <small>{sourceNames[sources[key]] ?? sources[key]}</small>}</dd></div>)}
      <dt>输出格式</dt><dd>{snapshot.format ? formats[snapshot.format] : '未指定'}{sources.format && <small>{sourceNames[sources.format] ?? sources.format}</small>}</dd>
      <dt>超时</dt><dd>{snapshot.timeout === null ? '未指定' : `${snapshot.timeout} 秒`}{sources.timeout && <small>{sourceNames[sources.timeout] ?? sources.timeout}</small>}</dd>
    </dl>
    <section><h4>Skills</h4>
      {sources.skills && <small className="muted">来源：{sourceNames[sources.skills] ?? sources.skills}</small>}
      {snapshot.skills.length === 0 ? <p className="muted">无</p> : <ul>{snapshot.skills.map(skill => <li key={skill.id}><strong>{skill.id}</strong> · {skillStates[skill.status]}
        {skill.delivery === 'prompt' && ' · 随首条用户消息传递（计划）'}{skill.version && <small className="muted"> · 版本 {skill.version}</small>}
      </li>)}</ul>}
    </section>
    <section><h4>小说资源</h4>
      {sources.resources && <small className="muted">来源：{sourceNames[sources.resources] ?? sources.resources}</small>}
      {snapshot.resourcesDeferred && <p className="role-warning">待运行时解析</p>}
      {resources.length === 0 ? (!snapshot.resourcesDeferred &&
        (role.resourceRules.length > 0 ? <p className="role-warning">未解析到资源</p> : <p className="muted">无</p>))
        : <ul>{resources.map(ref => {
        const detail = resourceDetails.find(item => refKey(item) === refKey(ref))
        return <li key={refKey(ref)}>{collectionNames[ref.collection]} · {detail?.title ?? ref.id}{detail && (detail.delivery === 'excerpt' ? ' · 摘录' : ' · 引用')}</li>
      })}</ul>}
    </section>
    <details>
      <summary>角色指令</summary>
      <p className="muted">传递：{snapshot.instructionMode === 'userMessage' ? '首条普通用户消息' : '不传递'}{sources.instructions && ` · 来源：${sourceNames[sources.instructions] ?? sources.instructions}`}</p>
      {role.instructions && <pre>{role.instructions}</pre>}
    </details>
    {Object.keys(snapshot.overrides).length > 0 && <details><summary>本次覆盖</summary>
      {(snapshot.overrides.addSkills || snapshot.overrides.removeSkills) && <p className="muted">角色原有 Skills：{role.skills.join('、') || '无'}</p>}
      <pre>{JSON.stringify(snapshot.overrides, null, 2)}</pre>
    </details>}
    {warnings.length > 0 && <details><summary>配置提醒</summary><ul>{warnings.map((issue, index) => <li key={index}>{issue}</li>)}</ul></details>}
  </article>
}
