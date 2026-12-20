import { useRef, useState } from 'react'
import ReactMarkdown, { defaultUrlTransform } from 'react-markdown'
import remarkMath from 'remark-math'
import rehypeKatex from 'rehype-katex'
import 'katex/dist/katex.min.css'
import { Download, Maximize2, X } from 'lucide-react'
import { blobUrl } from '../api'
import './graph.css'

export default function Markdown({ children, projectId }: { children: string; projectId: string }) {
  // Avoid loading remote pixels embedded by agents or untrusted references.
  return (
    <div className="ar-markdown">
      <ReactMarkdown
        remarkPlugins={[remarkMath]}
        rehypePlugins={[[rehypeKatex, { trust: false, maxSize: 50 }]]}
        urlTransform={(url, key) => {
          if (/^capsule:\/\/blobs\/[a-f0-9]{64}\.[a-z0-9]+$/i.test(url))
            return blobUrl(projectId, url)
          return key === 'src' ? undefined : defaultUrlTransform(url)
        }}
        components={{
          a: ({ href, children }) => (
            <a href={href} rel="noopener noreferrer" target="_blank">
              {children}
            </a>
          ),
          img: ({ src, alt }) =>
            src ? <img src={src} alt={alt} loading="lazy" /> : <span>{alt}</span>,
        }}
      >
        {children}
      </ReactMarkdown>
    </div>
  )
}

type Plot = { uri: string; name: string; caption?: string | null }
export function Gallery({ projectId, items }: { projectId: string; items: Plot[] }) {
  const [selected, select] = useState<Plot>()
  const dialog = useRef<HTMLDialogElement>(null)
  if (!items.length) return null
  return (
    <div className="ar-gallery">
      {items.map((item) => {
        const src = blobUrl(projectId, item.uri)
        const label = item.caption || item.name
        return /\.(png|svg|jpe?g|gif|webp)$/i.test(item.uri) ? (
          <button
            key={item.uri}
            type="button"
            onClick={() => {
              select(item)
              dialog.current?.showModal()
            }}
            aria-label={'放大 ' + label}
          >
            <img src={src} alt={label} loading="lazy" />
            <span>
              <Maximize2 size={14} />
              {label}
            </span>
          </button>
        ) : (
          <a key={item.uri} href={src} download={item.name}>
            <Download size={15} />
            {label}
          </a>
        )
      })}
      <dialog
        className="ar-zoom"
        ref={dialog}
        aria-label="放大图像"
        onClose={() => select(undefined)}
        onClick={(e) => {
          if (e.target === dialog.current) dialog.current?.close()
        }}
      >
        {selected && (
          <>
            <header>
              <strong>{selected.caption || selected.name}</strong>
              <a
                href={blobUrl(projectId, selected.uri)}
                download={selected.name}
                aria-label="下载图像"
              >
                <Download size={18} />
              </a>
              <button type="button" onClick={() => dialog.current?.close()} aria-label="关闭图像">
                <X size={19} />
              </button>
            </header>
            <img src={blobUrl(projectId, selected.uri)} alt={selected.caption || selected.name} />
          </>
        )}
      </dialog>
    </div>
  )
}
