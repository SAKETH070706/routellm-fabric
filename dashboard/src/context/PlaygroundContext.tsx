import * as React from 'react'
import type { PlaygroundExplainResponse, PolicyProfile, PrivacyClass } from '@/types/routellm'

const STORAGE_TRACE_KEY = 'routellm_latest_playground_trace'

interface PlaygroundContextValue {
  profile: PolicyProfile
  setProfile: React.Dispatch<React.SetStateAction<PolicyProfile>>
  privacyHint: PrivacyClass
  setPrivacyHint: React.Dispatch<React.SetStateAction<PrivacyClass>>
  maxTokens: number
  setMaxTokens: React.Dispatch<React.SetStateAction<number>>
  deadlineMs: string
  setDeadlineMs: React.Dispatch<React.SetStateAction<string>>
  clearNonce: number
  triggerClear: () => void
  latestTrace: PlaygroundExplainResponse | null
  setLatestTrace: (trace: PlaygroundExplainResponse | null) => void
}

const PlaygroundContext = React.createContext<PlaygroundContextValue | null>(null)

function readInitialTrace(): PlaygroundExplainResponse | null {
  try {
    const raw = sessionStorage.getItem(STORAGE_TRACE_KEY)
    if (raw) return JSON.parse(raw) as PlaygroundExplainResponse
  } catch {
    // ignore storage errors
  }
  return null
}

export function PlaygroundProvider({ children }: { children: React.ReactNode }) {
  const [profile, setProfile] = React.useState<PolicyProfile>('balanced')
  const [privacyHint, setPrivacyHint] = React.useState<PrivacyClass>('PUBLIC')
  const [maxTokens, setMaxTokens] = React.useState(2048)
  const [deadlineMs, setDeadlineMs] = React.useState('')
  const [clearNonce, setClearNonce] = React.useState(0)
  const [latestTrace, setLatestTraceState] = React.useState<PlaygroundExplainResponse | null>(
    readInitialTrace
  )

  const triggerClear = React.useCallback(() => {
    setClearNonce((n) => n + 1)
  }, [])

  const setLatestTrace = React.useCallback((trace: PlaygroundExplainResponse | null) => {
    setLatestTraceState(trace)
    try {
      if (trace) {
        sessionStorage.setItem(STORAGE_TRACE_KEY, JSON.stringify(trace))
      } else {
        sessionStorage.removeItem(STORAGE_TRACE_KEY)
      }
    } catch {
      // ignore storage errors
    }
  }, [])

  const value = React.useMemo<PlaygroundContextValue>(
    () => ({
      profile,
      setProfile,
      privacyHint,
      setPrivacyHint,
      maxTokens,
      setMaxTokens,
      deadlineMs,
      setDeadlineMs,
      clearNonce,
      triggerClear,
      latestTrace,
      setLatestTrace,
    }),
    [
      profile,
      privacyHint,
      maxTokens,
      deadlineMs,
      clearNonce,
      triggerClear,
      latestTrace,
      setLatestTrace,
    ]
  )

  return <PlaygroundContext.Provider value={value}>{children}</PlaygroundContext.Provider>
}

// eslint-disable-next-line react-refresh/only-export-components
export function usePlaygroundControls() {
  const ctx = React.useContext(PlaygroundContext)
  if (!ctx) {
    throw new Error('usePlaygroundControls must be used inside PlaygroundProvider')
  }
  return ctx
}
