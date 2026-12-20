import { useEffect, useRef, useState } from 'react'
import { Check, Copy, LoaderCircle, Send, Sparkles, Undo2 } from 'lucide-react'
import { api } from '../api'
import type { ModelPin } from '../types'
import './topic-advisor.css'
import VoiceInput, { type VoiceState } from './VoiceInput'

export type Draft = { title: string; statement: string; criteria: string }
type Reply = {
  reply: string
  draft: { title: string; statement: string; success_criteria: string[] }
}
type Turn = { role: 'user' | 'assistant'; text: string }
type Props = {
  voice: VoiceState
  open: boolean
  director: ModelPin | null
  draft: Draft
  setDraft: (value: Draft) => void
  busy: boolean
  setBusy: (value: boolean) => void
  configure: () => void
}
export function CopyDraft({ draft }: { draft: Draft }) {
  const [result, setResult] = useState('')
  useEffect(() => {
    setResult('')
  }, [draft])
  async function copy() {
    const text = [
      '课题名称',
      draft.title,
      '',
      '研究问题',
      draft.statement,
      '',
      '验收标准',
      draft.criteria,
    ].join('\n')
    try {
      await navigator.clipboard.writeText(text)
      setResult('已复制')
    } catch {
      setResult('请手动复制')
    }
  }
  return (
    <button
      className="ar-btn"
      type="button"
      disabled={!draft.title && !draft.statement && !draft.criteria}
      onClick={copy}
    >
      {result === '已复制' ? <Check size={14} /> : <Copy size={14} />}
      {result || '复制草稿'}
    </button>
  )
}

export default function TopicAdvisor({
  voice,
  open,
  director,
  draft,
  setDraft,
  busy,
  setBusy,
  configure,
}: Props) {
  const [message, setMessage] = useState('')
  const [history, setHistory] = useState<Turn[]>([])
  const [previous, setPrevious] = useState<Draft>()
  const [error, setError] = useState('')
  const log = useRef<HTMLDivElement>(null)
  const box = useRef<HTMLTextAreaElement>(null)
  const sending = useRef(false)
  useEffect(() => {
    if (open) box.current?.focus()
  }, [open])
  useEffect(() => {
    if (open && log.current) log.current.scrollTop = log.current.scrollHeight
  }, [open, history, busy, error])
  const [pendingText, setPendingText] = useState('')
  async function send(revision?: string) {
    const text = revision ?? message.trim()
    if (!text || busy || voice.active || sending.current || !director) return
    const form = box.current?.form
    if (!form) return
    const reserve = form.elements.namedItem('reserve') as HTMLInputElement
    if (!reserve.reportValidity()) return
    sending.current = true
    setPendingText(text)
    setError('')
    setBusy(true)
    try {
      const answer = await api<Reply>('/api/topic-advisor/chat', {
        method: 'POST',
        body: JSON.stringify({
          model_policy: { default: director, strict_pin: true, halt_on_error: true },
          reserve_percent: Number(reserve.value),
          message: text,
          history: history.slice(-24),
          draft: {
            title: draft.title,
            statement: draft.statement,
            success_criteria: draft.criteria
              .split('\n')
              .map((x) => x.trim())
              .filter(Boolean),
          },
        }),
      })
      const next = {
        title: answer.draft.title,
        statement: answer.draft.statement,
        criteria: answer.draft.success_criteria.join('\n'),
      }
      if (JSON.stringify(draft) !== JSON.stringify(next)) setPrevious(draft)
      setDraft(next)
      setHistory((old) => [
        ...old,
        { role: 'user', text },
        { role: 'assistant', text: answer.reply },
      ])
      if (!revision) setMessage('')
    } catch (e) {
      setError(e instanceof Error ? e.message : '生成失败，请重试。')
    } finally {
      sending.current = false
      setBusy(false)
    }
  }
  const provider = director
    ? { codex_cli: 'Codex CLI', agy_cli: 'AGY CLI', http_api: 'HTTP API' }[director.backend]
    : ''
  return (
    <section className="advisor" hidden={!open} aria-label="课题提示词助手">
      <div className="advisor-head">
        <b>
          <Sparkles size={16} />
          提示词助手
        </b>
        <button type="button" disabled={busy} onClick={configure}>
          {director ? '调整模型' : '选择模型'}
        </button>
      </div>
      <div className="advisor-model">
        研究指导 ·{' '}
        {director
          ? [provider, director.model, director.reasoning_effort || '默认强度'].join(' / ')
          : '请先设置研究指导或默认模型'}
      </div>
      <div className="advisor-log" ref={log} role="log" aria-live="polite">
        {!history.length && (
          <div className="advisor-intro">
            <strong>你想研究什么？</strong>
            <p>
              一句话就够了。我会提炼核心问题、必要约束和验收标准。背景资料由文献调研子代理在研究启动后另行检索。
            </p>
            <p>有数据、限制条件或特别想验证的猜想，也可以一并告诉我。</p>
          </div>
        )}
        {history.map((turn, i) => (
          <div key={i} className={'advisor-msg ' + turn.role}>
            {turn.text}
          </div>
        ))}
        {busy && (
          <>
            <div className="advisor-msg user">{pendingText}</div>
            <div className="advisor-working">
              <LoaderCircle className="animate-spin" size={15} />
              正在整理草稿…
            </div>
          </>
        )}
        {error && (
          <div className="effort-alert" role="alert">
            {error} 原稿和输入已保留。
          </div>
        )}
      </div>
      <div className="advisor-revisions">
        {previous && (
          <button
            type="button"
            className="advisor-undo"
            disabled={busy || voice.active}
            onClick={() => {
              setDraft(previous)
              setPrevious(draft)
            }}
          >
            <Undo2 size={14} />
            切换到上一版
          </button>
        )}
        {draft.statement.trim() && (
          <button
            type="button"
            className="advisor-undo"
            disabled={!director || busy || voice.active}
            title="请研究指导模型精简草稿，保留约束与验收标准"
            onClick={() =>
              void send(
                '请精简当前草稿，保留我明确要求的目标、约束和可验证的验收条件。去掉重复背景、综述和未经指定的示例路线，不补充新假设。',
              )
            }
          >
            精简草稿
          </button>
        )}
      </div>
      <div className="advisor-compose">
        <textarea
          ref={box}
          name="advisorMessage"
          readOnly={voice.active}
          aria-label="与提示词助手对话"
          rows={3}
          maxLength={8000}
          disabled={busy}
          placeholder={
            history.length
              ? '继续补充，或告诉我想改哪里…'
              : '例如，我想从第一性原理重新思考航磁反演。'
          }
          value={message}
          onChange={(e) => setMessage(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !e.nativeEvent.isComposing) {
              e.preventDefault()
              void send()
            }
          }}
        />
        <div>
          <VoiceInput
            {...voice}
            name="advisorMessage"
            label="提示词助手"
            onText={setMessage}
            disabled={busy}
          />
          <button
            type="button"
            className="ar-btn accent"
            title="Ctrl / ⌘ + Enter 发送"
            disabled={voice.active || !message.trim() || busy || !director}
            onClick={() => void send()}
          >
            <Send size={14} />
            {busy ? '生成中' : history.length ? '发送并修订' : '生成草稿'}
          </button>
        </div>
      </div>
      <small>普通话听写由浏览器处理，可能使用在线语音服务。文字可修改后再发送。</small>
      <small>
        发送时会将草稿和最近 12
        轮对话交给上方模型，使用其额度。不会自动创建课题。关闭前请复制需要保留的草稿。
      </small>
    </section>
  )
}
