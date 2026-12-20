import { useEffect, useState } from 'react'
import type { ResearchEvent } from '../types'

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  if (init.body && !(init.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  const res = await fetch(path, { ...init, headers })
  if (!res.ok) {
    const data = await res.json().catch(() => null)
    const msg = data?.detail
    throw new Error(Array.isArray(msg) ? msg.map((x) => x.msg).join(' · ') : msg || res.statusText)
  }
  return res.json()
}

export function blobUrl(id: string, uri: string) {
  const hash = uri.split('/').pop()?.split('.')[0]
  return '/api/projects/' + encodeURIComponent(id) + '/blobs/' + hash
}

export function useEvents(id: string, onEvent: (e: ResearchEvent) => void) {
  const [online, setOnline] = useState(false)
  useEffect(() => {
    if (!id) return
    let socket: WebSocket,
      closed = false,
      timer = 0,
      after = 0
    const connect = () => {
      socket = new WebSocket(
        (location.protocol === 'https:' ? 'wss://' : 'ws://') +
          location.host +
          '/ws/projects/' +
          encodeURIComponent(id) +
          '?after=' +
          after,
      )
      socket.onopen = () => setOnline(true)
      socket.onmessage = (e) => {
        if (closed) return
        const event: ResearchEvent = JSON.parse(e.data)
        if (event.seq <= after) return
        after = event.seq
        onEvent(event)
      }
      socket.onclose = () => {
        if (!closed) {
          setOnline(false)
          timer = window.setTimeout(connect, 1500)
        }
      }
    }
    connect()
    return () => {
      closed = true
      clearTimeout(timer)
      socket?.close()
    }
  }, [id, onEvent])
  return online
}
