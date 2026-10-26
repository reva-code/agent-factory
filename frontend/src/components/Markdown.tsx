import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { clsx } from './ui'

export function Markdown({ children, className, compact }: { children: string; className?: string; compact?: boolean }) {
  return (
    <div className={clsx('prose prose-sm prose-zinc max-w-none break-words dark:prose-invert prose-pre:bg-zinc-900 prose-pre:text-zinc-100 prose-headings:font-semibold',
      compact ? 'prose-headings:mt-3 prose-headings:mb-1.5 prose-h1:text-base prose-h2:text-sm prose-h3:text-sm prose-p:my-1.5'
        : 'prose-h1:text-xl prose-h2:text-lg prose-h3:text-base', className)}>
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{children}</ReactMarkdown>
    </div>
  )
}
