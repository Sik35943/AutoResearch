import { useEffect, useRef, useState } from 'react'
import { Mic, Square } from 'lucide-react'

interface Recognition {
  lang: string
  continuous: boolean
  interimResults: boolean
  onresult: (event: { results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }> }) => void
  onerror: (event: { error: string }) => void
  onstart: () => void
  onend: () => void
  start: () => void
  stop: () => void
  abort: () => void
}
type SpeechWindow = Window & {
  SpeechRecognition?: new () => Recognition
  webkitSpeechRecognition?: new () => Recognition
}
const hints: Record<string, string> = {
  'not-allowed': '麦克风权限未开启，请检查浏览器的站点权限。',
  'service-not-allowed': '当前浏览器没有启用语音识别服务。',
  'audio-capture': '未能使用麦克风，请检查输入设备。',
  'no-speech': '没有听清，请重试。',
  network: '无法连接浏览器语音服务。',
  'language-not-supported': '当前浏览器不支持普通话识别。',
}
const alternative = /Windows/i.test(navigator.userAgent)
  ? '也可在输入框按 Win + H 听写。'
  : '也可使用系统键盘听写。'

export type VoiceState = {
  active: boolean
  setActive: (active: boolean) => void
}
type Props = VoiceState & {
  name: string
  label: string
  disabled: boolean
  onText: (value: string) => void
}

export default function VoiceInput({ name, label, disabled, onText, active, setActive }: Props) {
  const [phase, setPhase] = useState<'idle' | 'starting' | 'listening' | 'finishing'>('idle')
  const [hint, setHint] = useState('')
  const session = useRef<Recognition | null>(null)
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => {
    function cancel() {
      const current = session.current
      session.current = null
      clearTimeout(timer.current)
      if (current) {
        setActive(false)
        setPhase('idle')
        current.abort()
      }
    }
    function visibility() {
      if (document.hidden) cancel()
    }
    document.addEventListener('visibilitychange', visibility)
    return () => {
      document.removeEventListener('visibilitychange', visibility)
      cancel()
    }
  }, [setActive])

  function toggle(button: HTMLButtonElement) {
    const field = button.form?.elements.namedItem(name)
    if (!(field instanceof HTMLTextAreaElement || field instanceof HTMLInputElement)) return
    const current = session.current
    if (current) {
      if (phase === 'finishing' || phase === 'starting') {
        session.current = null
        clearTimeout(timer.current)
        setActive(false)
        setPhase('idle')
        current.abort()
        return
      }
      setPhase('finishing')
      timer.current = window.setTimeout(() => {
        if (session.current !== current) return
        session.current = null
        setActive(false)
        setPhase('idle')
        current.abort()
        setHint('已停止，请核对识别文字。')
      }, 3500)
      current.stop()
      return
    }
    if (disabled || active) return
    const api = window as SpeechWindow
    const Speech = api.SpeechRecognition ?? api.webkitSpeechRecognition
    const fail = (reason: string) => {
      setHint(reason + alternative)
      field.focus()
    }
    if (!Speech) return fail('当前浏览器不支持语音识别。')
    const original = field.value
    const at = field.selectionStart ?? original.length
    const end = field.selectionEnd ?? at
    const prefix = original.slice(0, at),
      suffix = original.slice(end)
    const max = field.maxLength < 0 ? Infinity : field.maxLength - prefix.length - suffix.length
    if (max <= 0) return fail('已达到输入长度上限。')
    let heard = ''
    setHint('')
    try {
      const recognizer = new Speech()
      session.current = recognizer
      recognizer.lang = 'zh-CN'
      recognizer.continuous = true
      recognizer.interimResults = true
      const finish = (error?: string) => {
        if (session.current !== recognizer) return
        clearTimeout(timer.current)
        session.current = null
        setPhase('idle')
        setActive(false)
        if (error) fail(error)
        else if (!heard) fail(hints['no-speech'])
        else if (heard.length > max) setHint('已达到输入长度上限，请核对末尾内容。')
        if (heard)
          requestAnimationFrame(() => {
            if (!field.isConnected || session.current) return
            field.focus()
            const pos = at + Math.min(heard.length, max)
            field.setSelectionRange(pos, pos)
          })
      }
      recognizer.onstart = () => {
        if (session.current === recognizer) setPhase('listening')
      }
      recognizer.onresult = (e) => {
        if (session.current !== recognizer) return
        // Each event contains all final segments plus the latest interim hypotheses.
        const next = Array.from(e.results, (r) => r[0].transcript).join('')
        if (!next.trim()) return
        heard = next
        onText(prefix + heard.slice(0, max) + suffix)
      }
      recognizer.onend = () => finish()
      recognizer.onerror = (e) => finish(hints[e.error] ?? '语音识别中断。')
      setActive(true)
      setPhase('starting')
      recognizer.start()
    } catch {
      session.current = null
      setActive(false)
      setPhase('idle')
      fail('语音识别无法启动。')
    }
  }
  const recording = phase !== 'idle'
  const title =
    phase === 'starting'
      ? '取消连接'
      : phase === 'finishing'
        ? '结束识别'
        : phase === 'listening'
          ? '停止听写'
          : '语音输入'
  return (
    <span className="voice-wrap">
      <button
        type="button"
        className="voice-btn"
        aria-label={label + ' · ' + title}
        aria-pressed={recording}
        title={recording ? title : '普通话听写，浏览器可能使用在线语音服务'}
        onMouseDown={(e) => e.preventDefault()}
        disabled={disabled || (!recording && active)}
        onClick={(e) => toggle(e.currentTarget)}
      >
        {recording ? <Square size={12} fill="currentColor" /> : <Mic size={15} />}
        {phase === 'finishing'
          ? '识别中…'
          : phase === 'starting'
            ? '连接中…'
            : phase === 'listening'
              ? '停止听写'
              : '语音输入'}
      </button>
      {hint && (
        <span className="voice-hint" role="status">
          {hint}
        </span>
      )}
    </span>
  )
}
