import { StrictMode, useCallback, useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Link, Route, Routes, useParams } from 'react-router'
import './styles.css'

type JsonObject = Record<string, unknown>
type RuntimeConfig = { apiBase: string; version: string }
type ProbeResult =
  | { state: 'idle' | 'pending' }
  | { state: 'pass'; data: JsonObject }
  | { state: 'fail'; message: string; data?: JsonObject }

declare global {
  interface Window {
    CNPL_BASELINE_CONFIG?: RuntimeConfig
  }
}

const checks = [
  { id: 'postgres', title: 'PostgreSQL', detail: '事务写入、只读副本与 pgvector 向量查询' },
  { id: 'redis', title: 'Redis Cluster', detail: '跨槽读写、TTL 与清除测试键后的回源' },
  { id: 'rabbitmq', title: 'RabbitMQ', detail: '发布确认、消费确认、重复消息与死信' },
] as const

function isObject(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function versionPayload(data: JsonObject) {
  return typeof data.version === 'string' && typeof data.commit === 'string' && typeof (data.podName ?? data.pod) === 'string'
}

function useProbe(url: string, method: 'GET' | 'POST') {
  const [result, setResult] = useState<ProbeResult>({ state: 'idle' })
  const inFlight = useRef<AbortController | null>(null)

  useEffect(() => () => {
    inFlight.current?.abort()
    inFlight.current = null
  }, [])

  const run = useCallback(async () => {
    if (inFlight.current) return
    const controller = new AbortController()
    inFlight.current = controller
    const deadline = AbortSignal.timeout(45_000)
    setResult({ state: 'pending' })
    try {
      const response = await fetch(url, {
        method,
        signal: AbortSignal.any([controller.signal, deadline]),
        cache: 'no-store',
        mode: 'same-origin',
        redirect: 'error',
        headers: { Accept: 'application/json' },
      })
      const payload: unknown = await response.json().catch(() => undefined)
      if (controller.signal.aborted) return

      if (response.ok && isObject(payload) && (method === 'GET' ? versionPayload(payload) : payload.status === 'pass')) {
        setResult({ state: 'pass', data: payload })
      } else {
        const data = isObject(payload) ? payload : undefined
        const fallback = response.ok ? '接口响应格式不符合约定。' : `接口返回 HTTP ${response.status}`
        const message = typeof data?.message === 'string' ? data.message : fallback
        setResult({ state: 'fail', message, data })
      }
    } catch {
      if (!controller.signal.aborted) {
        setResult({ state: 'fail', message: deadline.aborted ? '请求超时，请重试。' : '无法连接服务，请重试。' })
      }
    } finally {
      if (inFlight.current === controller) inFlight.current = null
    }
  }, [method, url])

  return { result, run }
}

function VersionPanel({ config }: { config: RuntimeConfig }) {
  const { result, run } = useProbe(`${config.apiBase}/version`, 'GET')
  useEffect(() => { void run() }, [run])

  return (
    <section className="version" aria-labelledby="version-title">
      <div className="section-heading">
        <h2 id="version-title">运行版本</h2>
        <button type="button" className="secondary" disabled={result.state === 'pending'} onClick={() => void run()}>
          {result.state === 'pending' ? '查询中…' : '刷新版本'}
        </button>
      </div>
      <dl className="version-grid" aria-live="polite">
        <div><dt>前端</dt><dd>{config.version}</dd></div>
        <div><dt>后端</dt><dd>{result.state === 'pass' ? String(result.data.version) : '—'}</dd></div>
        <div><dt>后端提交</dt><dd>{result.state === 'pass' ? String(result.data.commit) : '—'}</dd></div>
        <div><dt>后端副本</dt><dd>{result.state === 'pass' ? String(result.data.podName ?? result.data.pod) : '—'}</dd></div>
      </dl>
      {result.state === 'fail' && <p className="failed" role="alert">{result.message}</p>}
    </section>
  )
}

function CheckCard({ check, apiBase, detail }: { check: typeof checks[number]; apiBase: string; detail?: boolean }) {
  const { result, run } = useProbe(`${apiBase}/checks/${check.id}`, 'POST')
  const heading = `check-${check.id}`
  return (
    <section className="check" aria-labelledby={heading}>
      <h2 id={heading}>
        {detail ? check.title : <Link to={`/checks/${check.id}`}>{check.title}</Link>}
      </h2>
      <p>{check.detail}</p>
      <button type="button" disabled={result.state === 'pending'} onClick={() => void run()} aria-label={`运行 ${check.title} 验证`}>
        {result.state === 'pending' ? '验证中…' : '运行验证'}
      </button>
      {result.state === 'pass' && (
        <div className="evidence" role="status">
          <strong>验证通过</strong>
          <pre>{JSON.stringify(result.data, null, 2)}</pre>
        </div>
      )}
      {result.state === 'fail' && (
        <div className="failed evidence" role="alert">
          <strong>{result.message}</strong>
          {result.data && <pre>{JSON.stringify(result.data, null, 2)}</pre>}
        </div>
      )}
    </section>
  )
}

function CheckDetail({ apiBase }: { apiBase: string }) {
  const { check: id } = useParams()
  const check = checks.find(entry => entry.id === id)
  if (!check) return <UnknownRoute />
  return (
    <>
      <p className="breadcrumb"><Link to="/">返回全部验证</Link></p>
      <CheckCard key={check.id} check={check} apiBase={apiBase} detail />
    </>
  )
}

function UnknownRoute() {
  return <p>没有此验证页面。 <Link to="/">返回全部验证</Link></p>
}

function App() {
  const config = window.CNPL_BASELINE_CONFIG
  const configured = typeof config?.apiBase === 'string'
    && /^\/[a-z0-9-]+(?:\/[a-z0-9-]+)*$/.test(config.apiBase)
    && typeof config.version === 'string'

  return (
    <main className="layout">
      <header>
        <h1>Baseline</h1>
        <p>查看当前部署并验证数据服务</p>
      </header>
      {configured ? (
        <>
          <VersionPanel config={config} />
          <Routes>
            <Route path="/" element={
              <div className="checks" aria-label="数据服务验证">
                {checks.map(check => <CheckCard key={check.id} check={check} apiBase={config.apiBase} />)}
              </div>
            } />
            <Route path="/checks/:check" element={<CheckDetail apiBase={config.apiBase} />} />
            <Route path="*" element={<UnknownRoute />} />
          </Routes>
        </>
      ) : <p className="failed" role="alert">无法读取运行配置，请检查当前部署。</p>}
    </main>
  )
}

createRoot(document.getElementById('root')!).render(
  <StrictMode><BrowserRouter><App /></BrowserRouter></StrictMode>,
)
