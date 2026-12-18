import * as React from 'react'
import {
  ArrowUp,
  Check,
  Copy,
  FileText,
  Loader2,
  Plus,
  RotateCcw,
  Sparkles,
  Trash2,
  Undo2,
  X,
} from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { CoolMode } from '@/components/ui/cool-mode'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { ShimmerButton } from '@/components/dashboard/MagicPrimitives'
import { useAuth } from '@/context/AuthContext'
import { usePlaygroundControls } from '@/context/PlaygroundContext'
import {
  deleteKnowledgeDocument,
  fetchKnowledgeDocuments,
  fetchModelsHealth,
  runPlaygroundRequest,
  uploadKnowledgeFiles,
} from '@/lib/api'
import { POLICY_PROFILES } from '@/lib/mock-data'
import type {
  KnowledgeDocument,
  PlaygroundExplainResponse,
  PolicyProfile,
  PrivacyClass,
} from '@/types/routellm'

interface AttachedImage {
  id: string
  name: string
  dataUrl: string
}

interface ChatTurn {
  id: string
  role: 'user' | 'assistant'
  content: string
  privacyHint: PrivacyClass
  attachments?: string[]
  images?: string[]
  trace?: PlaygroundExplainResponse
  error?: string
}

const IMAGE_EXT_RE = /\.(png|jpe?g|webp|gif)$/i

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      if (typeof reader.result === 'string') {
        resolve(reader.result)
      } else {
        reject(new Error(`Unable to read image '${file.name}'.`))
      }
    }
    reader.onerror = () => reject(new Error(`Unable to read image '${file.name}'.`))
    reader.readAsDataURL(file)
  })
}

const MARKDOWN_IMAGE_RE = /!\[([^\]]*)\]\(([^)\s]+)\)/g

function renderAssistantContent(content: string) {
  const parts: React.ReactNode[] = []
  let lastIndex = 0
  let match: RegExpExecArray | null
  MARKDOWN_IMAGE_RE.lastIndex = 0

  while ((match = MARKDOWN_IMAGE_RE.exec(content)) !== null) {
    const before = content.slice(lastIndex, match.index).trim()
    if (before) {
      parts.push(
        <p key={`txt-${lastIndex}`} className="whitespace-pre-wrap text-foreground/95">
          {before}
        </p>
      )
    }
    const alt = match[1] || 'Generated image'
    const src = match[2]
    if (/^(https?:\/\/|data:image\/)/i.test(src)) {
      parts.push(
        <div key={`img-${match.index}`} className="my-2">
          <a href={src} target="_blank" rel="noreferrer" className="block w-fit">
            <img
              src={src}
              alt={alt}
              className="max-h-96 max-w-full rounded-2xl border border-primary/25 bg-white/60 object-contain shadow-md transition-transform hover:scale-[1.01]"
            />
          </a>
        </div>
      )
    }
    lastIndex = match.index + match[0].length
  }

  const remaining = content.slice(lastIndex).trim()
  if (remaining) {
    parts.push(
      <p key={`txt-${lastIndex}`} className="whitespace-pre-wrap text-foreground/95">
        {remaining}
      </p>
    )
  }

  if (parts.length === 0) {
    return <p className="whitespace-pre-wrap text-foreground/95">{content}</p>
  }
  return <div className="space-y-2">{parts}</div>
}

export default function Playground() {
  const { user } = useAuth()
  const {
    profile,
    setProfile,
    privacyHint,
    maxTokens,
    deadlineMs,
    clearNonce,
    setLatestTrace,
  } = usePlaygroundControls()

  const [prompt, setPrompt] = React.useState('')
  const [loading, setLoading] = React.useState(false)
  const [uploading, setUploading] = React.useState(false)
  const [uploadError, setUploadError] = React.useState<string | null>(null)
  const [attachedDocs, setAttachedDocs] = React.useState<KnowledgeDocument[]>([])
  const [attachedImages, setAttachedImages] = React.useState<AttachedImage[]>([])
  const [turns, setTurns] = React.useState<ChatTurn[]>([])
  const [vendorMap, setVendorMap] = React.useState<Record<string, string>>({})
  const [copiedId, setCopiedId] = React.useState<string | null>(null)

  const scrollRef = React.useRef<HTMLDivElement>(null)
  const textareaRef = React.useRef<HTMLTextAreaElement>(null)
  const fileInputRef = React.useRef<HTMLInputElement>(null)

  React.useEffect(() => {
    fetchModelsHealth().then((res) => {
      const map: Record<string, string> = {}
      for (const m of res.models) {
        map[m.id] = m.vendor_model
      }
      setVendorMap(map)
    })
    fetchKnowledgeDocuments()
      .then((docs) => {
        setAttachedDocs(docs.filter((d) => d.uploaded))
      })
      .catch(() => {})
  }, [])

  React.useEffect(() => {
    if (clearNonce > 0) {
      setTurns([])
      setPrompt('')
      textareaRef.current?.focus()
    }
  }, [clearNonce])

  React.useEffect(() => {
    const el = scrollRef.current
    if (el) {
      el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
    }
  }, [turns, loading])

  const sendPrompt = async (
    text: string,
    overridePrivacy?: PrivacyClass,
    skipAppendUser = false,
    overrideImages?: string[]
  ) => {
    const imageUrls =
      overrideImages ?? attachedImages.map((img) => img.dataUrl)
    const trimmed = text.trim() || (imageUrls.length > 0 ? 'Analyze this image.' : '')
    if (!trimmed || loading) return

    const activePrivacy = overridePrivacy ?? privacyHint
    const docIds = attachedDocs.map((d) => d.source_id)
    if (!skipAppendUser) {
      setTurns((prev) => [
        ...prev,
        {
          id: `user_${Date.now()}`,
          role: 'user',
          content: trimmed,
          privacyHint: activePrivacy,
          attachments: docIds.length > 0 ? docIds : undefined,
          images: imageUrls.length > 0 ? imageUrls : undefined,
        },
      ])
      setPrompt('')
      if (!overrideImages && attachedImages.length > 0) {
        setAttachedImages([])
      }
    }

    setLoading(true)
    try {
      const parsedDeadline = deadlineMs.trim() ? Number(deadlineMs) : undefined
      const res = await runPlaygroundRequest({
        prompt: trimmed,
        profile,
        privacyHint: activePrivacy,
        maxTokens,
        deadlineMs: parsedDeadline && !Number.isNaN(parsedDeadline) ? parsedDeadline : undefined,
        tools: docIds.length > 0 ? ['kb_retrieval'] : undefined,
        documentIds: docIds.length > 0 ? docIds : undefined,
        images: imageUrls.length > 0 ? imageUrls : undefined,
      })

      setLatestTrace(res)
      setTurns((prev) => [
        ...prev,
        {
          id: `asst_${Date.now()}`,
          role: 'assistant',
          content: res.answer,
          privacyHint: activePrivacy,
          trace: res,
        },
      ])
    } catch (err) {
      setTurns((prev) => [
        ...prev,
        {
          id: `err_${Date.now()}`,
          role: 'assistant',
          content: 'Unable to complete routing request.',
          privacyHint: activePrivacy,
          error: err instanceof Error ? err.message : 'Request failed',
        },
      ])
    } finally {
      setLoading(false)
      textareaRef.current?.focus()
    }
  }

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    void sendPrompt(prompt)
  }

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      void sendPrompt(prompt)
    }
  }

  const handleRetry = () => {
    if (loading || turns.length === 0) return
    const lastUserIdx = [...turns].reverse().findIndex((t) => t.role === 'user')
    if (lastUserIdx === -1) return
    const actualIdx = turns.length - 1 - lastUserIdx
    const lastUser = turns[actualIdx]
    setTurns(turns.slice(0, actualIdx + 1))
    void sendPrompt(lastUser.content, lastUser.privacyHint, true, lastUser.images)
  }

  const handleUndo = () => {
    if (loading || turns.length === 0) return
    const lastUserIdx = [...turns].reverse().findIndex((t) => t.role === 'user')
    if (lastUserIdx === -1) {
      setTurns([])
      return
    }
    const actualIdx = turns.length - 1 - lastUserIdx
    setTurns(turns.slice(0, actualIdx))
  }

  const handleClear = () => {
    if (loading) return
    setTurns([])
    setPrompt('')
    textareaRef.current?.focus()
  }

  const handleCopy = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopiedId(id)
      window.setTimeout(() => setCopiedId((curr) => (curr === id ? null : curr)), 1500)
    } catch {
      // ignore clipboard errors
    }
  }

  const handleFilesSelected = async (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return
    setUploading(true)
    setUploadError(null)
    try {
      const allFiles = Array.from(fileList)
      const imageFiles = allFiles.filter(
        (f) => f.type.startsWith('image/') || IMAGE_EXT_RE.test(f.name)
      )
      const docFiles = allFiles.filter(
        (f) => !f.type.startsWith('image/') && !IMAGE_EXT_RE.test(f.name)
      )

      if (imageFiles.length > 0) {
        const loadedImages: AttachedImage[] = []
        for (const imgFile of imageFiles) {
          if (imgFile.size > 8 * 1024 * 1024) {
            throw new Error(`Image '${imgFile.name}' exceeds the 8 MB limit.`)
          }
          const dataUrl = await readFileAsDataUrl(imgFile)
          loadedImages.push({
            id: `img_${Date.now()}_${Math.random().toString(16).slice(2, 8)}`,
            name: imgFile.name,
            dataUrl,
          })
        }
        setAttachedImages((prev) => [...prev, ...loadedImages])
      }

      if (docFiles.length > 0) {
        const docs = await uploadKnowledgeFiles(docFiles)
        setAttachedDocs(docs.filter((d) => d.uploaded))
      }
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : 'Failed to upload file(s).')
    } finally {
      setUploading(false)
      if (fileInputRef.current) {
        fileInputRef.current.value = ''
      }
      textareaRef.current?.focus()
    }
  }

  const handleRemoveDoc = async (sourceId: string) => {
    setUploadError(null)
    try {
      const docs = await deleteKnowledgeDocument(sourceId)
      setAttachedDocs(docs.filter((d) => d.uploaded))
    } catch {
      setAttachedDocs((prev) => prev.filter((d) => d.source_id !== sourceId))
    }
  }

  const firstName = (user?.name ?? 'there').split(' ')[0]

  return (
    <div className="chat-vibrant-surface relative flex h-[calc(100vh-3.5rem)] w-full flex-col overflow-hidden">
      {/* Ambient vibrant aurora glows + subtle luminous dot texture */}
      <div
        aria-hidden
        className="animate-chat-aurora pointer-events-none absolute -top-24 -left-20 h-80 w-80 rounded-full bg-cyan-400/25 blur-3xl dark:bg-cyan-500/20"
      />
      <div
        aria-hidden
        className="animate-chat-aurora pointer-events-none absolute top-1/4 -right-24 h-96 w-96 rounded-full bg-indigo-500/20 blur-3xl [animation-delay:-5s] dark:bg-indigo-500/25"
      />
      <div
        aria-hidden
        className="animate-chat-aurora pointer-events-none absolute -bottom-24 left-1/3 h-80 w-80 rounded-full bg-blue-500/20 blur-3xl [animation-delay:-9s] dark:bg-blue-600/20"
      />
      <div
        aria-hidden
        className="login-dot-grid pointer-events-none absolute inset-0 opacity-35 dark:opacity-25"
      />

      <div className="relative z-10 mx-auto flex h-full w-full max-w-4xl flex-col px-4 py-4 md:px-6">
        {/* Gemini-style borderless conversation canvas */}
        <div ref={scrollRef} className="flex-1 overflow-y-auto px-1 py-2 sm:px-4">
          {turns.length === 0 ? (
            <div className="animate-page-enter mx-auto flex h-full max-w-2xl flex-col justify-center">
              <div className="space-y-2">
                <h2 className="text-3xl font-semibold tracking-tight sm:text-4xl">
                  <span className="bg-gradient-to-r from-[#1d4ed8] via-[#2563eb] to-[#06b6d4] bg-clip-text text-transparent">
                    Hello, {firstName}
                  </span>
                </h2>
                <p className="text-xl font-medium text-muted-foreground sm:text-2xl">
                  Where should we start?
                </p>
              </div>
            </div>
          ) : (
            <div className="mx-auto max-w-3xl space-y-7 pb-4">
              {turns.map((turn) =>
                turn.role === 'user' ? (
                  <div key={turn.id} className="animate-page-enter flex justify-end">
                    <div className="max-w-[78%] space-y-1.5 rounded-3xl rounded-br-md bg-gradient-to-br from-[#2563eb] via-[#3b82f6] to-[#4f46e5] px-5 py-3 text-sm leading-relaxed text-white shadow-md shadow-blue-500/20">
                      {turn.images && turn.images.length > 0 && (
                        <div className="flex flex-wrap gap-2 pb-1">
                          {turn.images.map((src, idx) => (
                            <img
                              key={`${turn.id}-img-${idx}`}
                              src={src}
                              alt={`Uploaded attachment ${idx + 1}`}
                              className="max-h-48 max-w-full rounded-2xl border border-white/25 object-contain"
                            />
                          ))}
                        </div>
                      )}
                      {turn.attachments && turn.attachments.length > 0 && (
                        <div className="flex flex-wrap gap-1.5">
                          {turn.attachments.map((name) => (
                            <span
                              key={name}
                              className="inline-flex items-center gap-1 rounded-full border border-white/25 bg-white/15 px-2 py-0.5 text-[11px] font-medium text-white backdrop-blur-xs"
                            >
                              <FileText className="size-3" />
                              {name}
                            </span>
                          ))}
                        </div>
                      )}
                      <p className="whitespace-pre-wrap">{turn.content}</p>
                    </div>
                  </div>
                ) : (
                  <div key={turn.id} className="animate-page-enter flex items-start gap-3.5">
                    <div className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-full border border-primary/25 bg-white/85 text-primary shadow-sm backdrop-blur-md dark:bg-card/85">
                      <Sparkles className="size-4" />
                    </div>
                  <div className="min-w-0 flex-1 space-y-2 text-sm leading-relaxed">
                    {turn.trace && (
                      <div className="flex flex-wrap items-center gap-1.5">
                        <p className="font-mono text-xs font-medium text-muted-foreground">
                          [{vendorMap[turn.trace.meta.model_id] ?? turn.trace.meta.model_id}]
                        </p>
                        {turn.trace.meta.tools_used.map((tool) => (
                          <Badge
                            key={tool}
                            variant="secondary"
                            className="h-5 rounded-full px-2 text-[10px] font-medium text-primary"
                          >
                            {tool === 'kb_retrieval'
                              ? 'RAG'
                              : tool === 'web_search'
                                ? 'Web Search'
                                : tool === 'image_generation'
                                  ? 'FLUX.1 Schnell'
                                  : tool}
                          </Badge>
                        ))}
                      </div>
                    )}
                    {turn.error ? (
                      <p className="text-destructive">{turn.error}</p>
                    ) : (
                      renderAssistantContent(turn.content)
                    )}
                    {!turn.error && (
                      <div className="flex items-center gap-1 pt-0.5">
                        <Button
                          type="button"
                          variant="ghost"
                          size="xs"
                          onClick={() => void handleCopy(turn.id, turn.content)}
                          className="h-7 gap-1 rounded-full px-2.5 text-[11px] text-muted-foreground hover:text-foreground"
                        >
                          {copiedId === turn.id ? (
                            <>
                              <Check className="size-3 text-primary" />
                              Copied
                            </>
                          ) : (
                            <>
                              <Copy className="size-3" />
                              Copy
                            </>
                          )}
                        </Button>
                      </div>
                    )}
                  </div>
                </div>
              )
            )}

            {loading && (
              <div className="animate-page-enter flex items-start gap-3.5">
                <div className="flex size-8 shrink-0 items-center justify-center rounded-full border border-border bg-card text-primary">
                  <Sparkles className="size-4 animate-pulse" />
                </div>
                <div className="flex-1 space-y-2 pt-1.5">
                  <div className="h-3 w-3/4 animate-pulse rounded-full bg-secondary" />
                  <div className="h-3 w-1/2 animate-pulse rounded-full bg-secondary/70" />
                </div>
              </div>
            )}
          </div>
        )}
      </div>

      {/* Gemini-style floating pill composer with PDF upload + inline Chat Parameters bar */}
      <form onSubmit={handleSubmit} className="mx-auto w-full max-w-3xl space-y-2 px-2 pb-2 sm:px-0">
        <input
          ref={fileInputRef}
          type="file"
          multiple
          accept=".pdf,.txt,.md,.csv,.json,.py,.yaml,.yml,.log,.png,.jpg,.jpeg,.webp,.gif,image/*"
          className="hidden"
          onChange={(e) => void handleFilesSelected(e.target.files)}
        />

        {uploadError && (
          <div className="flex items-center justify-between rounded-2xl border border-destructive/30 bg-destructive/10 px-3.5 py-2 text-xs text-destructive">
            <span>{uploadError}</span>
            <button
              type="button"
              onClick={() => setUploadError(null)}
              className="ml-2 rounded-full p-0.5 hover:bg-destructive/15"
              aria-label="Dismiss upload error"
            >
              <X className="size-3.5" />
            </button>
          </div>
        )}

        <div className="rounded-[26px] border border-primary/20 bg-white/80 px-4 py-3 shadow-lg shadow-blue-500/10 backdrop-blur-xl transition-colors focus-within:border-primary/65 dark:bg-card/80">
          {(attachedDocs.length > 0 || attachedImages.length > 0) && (
            <div className="mb-2.5 flex flex-wrap items-center gap-1.5">
              {attachedImages.map((img) => (
                <span
                  key={img.id}
                  className="inline-flex items-center gap-1.5 rounded-full border border-primary/30 bg-primary/8 py-1 pl-1.5 pr-1.5 text-xs font-medium text-foreground"
                >
                  <img
                    src={img.dataUrl}
                    alt={img.name}
                    className="size-5 rounded-full object-cover"
                  />
                  <span className="max-w-40 truncate">{img.name}</span>
                  <button
                    type="button"
                    onClick={() =>
                      setAttachedImages((prev) => prev.filter((item) => item.id !== img.id))
                    }
                    aria-label={`Remove ${img.name}`}
                    className="rounded-full p-0.5 text-muted-foreground transition-colors hover:bg-primary/15 hover:text-foreground"
                  >
                    <X className="size-3" />
                  </button>
                </span>
              ))}
              {attachedDocs.map((doc) => (
                <span
                  key={doc.source_id}
                  title={`${doc.source_id} (${doc.chunk_count} RAG chunks indexed)`}
                  className="inline-flex items-center gap-1.5 rounded-full border border-primary/30 bg-primary/8 py-1 pl-2.5 pr-1.5 text-xs font-medium text-foreground"
                >
                  <FileText className="size-3.5 shrink-0 text-primary" />
                  <span className="max-w-44 truncate">{doc.source_id}</span>
                  <span className="text-[10px] text-muted-foreground">
                    {doc.chunk_count}c
                  </span>
                  <button
                    type="button"
                    onClick={() => void handleRemoveDoc(doc.source_id)}
                    aria-label={`Remove ${doc.source_id}`}
                    className="rounded-full p-0.5 text-muted-foreground transition-colors hover:bg-primary/15 hover:text-foreground"
                  >
                    <X className="size-3" />
                  </button>
                </span>
              ))}
            </div>
          )}

          <textarea
            ref={textareaRef}
            id="playground-prompt"
            rows={1}
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder={
              attachedImages.length > 0
                ? 'Ask about the attached image(s)...'
                : attachedDocs.length > 0
                  ? `Ask about ${attachedDocs.map((d) => d.source_id).join(', ')}...`
                  : 'Ask RouteLLM...'
            }
            className="max-h-40 min-h-8 w-full resize-none bg-transparent text-sm text-foreground outline-none placeholder:text-muted-foreground"
          />

          <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2">
            {/* Upload (+) + Policy Profile + quick actions inside the bar */}
            <div className="flex flex-wrap items-center gap-1.5">
              <Button
                type="button"
                variant="outline"
                size="icon-sm"
                disabled={uploading}
                onClick={() => fileInputRef.current?.click()}
                aria-label="Upload PDF, document, or image"
                title="Upload PDF, document (RAG), or image (Vision)"
                className="size-7 rounded-full border-border bg-background hover:border-primary/50 hover:bg-primary/10 hover:text-primary"
              >
                {uploading ? (
                  <Loader2 className="size-3.5 animate-spin text-primary" />
                ) : (
                  <Plus className="size-4" />
                )}
              </Button>

              <Select
                value={profile}
                onValueChange={(v) => setProfile((v as PolicyProfile) ?? 'balanced')}
              >
                <SelectTrigger
                  aria-label="Policy Profile"
                  className="h-7 w-auto gap-1.5 rounded-full border bg-background px-2.5 text-[11px] font-medium"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {Object.entries(POLICY_PROFILES).map(([key, cfg]) => (
                    <SelectItem key={key} value={key}>
                      {cfg.label} (tau={cfg.tau.toFixed(2)})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>

              {turns.length > 0 && (
                <>
                  <Button
                    type="button"
                    variant="ghost"
                    size="xs"
                    disabled={loading}
                    onClick={handleRetry}
                    title="Retry last message"
                    className="h-7 gap-1 rounded-full px-2 text-[11px] text-muted-foreground hover:text-foreground"
                  >
                    <RotateCcw className="size-3" />
                    Retry
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="xs"
                    disabled={loading}
                    onClick={handleUndo}
                    title="Undo last turn"
                    className="h-7 gap-1 rounded-full px-2 text-[11px] text-muted-foreground hover:text-foreground"
                  >
                    <Undo2 className="size-3" />
                    Undo
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="xs"
                    disabled={loading}
                    onClick={handleClear}
                    title="Clear chat"
                    className="h-7 gap-1 rounded-full px-2 text-[11px] text-muted-foreground hover:text-foreground"
                  >
                    <Trash2 className="size-3" />
                    Clear
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="xs"
                    disabled={loading}
                    onClick={handleClear}
                    title="New Chat"
                    className="h-7 gap-1 rounded-full px-2 text-[11px] text-primary hover:bg-primary/10"
                  >
                    <Plus className="size-3" />
                    New Chat
                  </Button>
                </>
              )}
            </div>

            <CoolMode>
              <ShimmerButton
                type="submit"
                size="icon-sm"
                disabled={loading || (!prompt.trim() && attachedImages.length === 0)}
                aria-label="Submit prompt"
                className="size-9 shrink-0 rounded-full p-0"
              >
                <ArrowUp className="size-4" />
              </ShimmerButton>
            </CoolMode>
          </div>
        </div>
      </form>
      </div>
    </div>
  )
}
