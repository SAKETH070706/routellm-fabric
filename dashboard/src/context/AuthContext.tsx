import * as React from 'react'
import { loginAdmin } from '@/lib/api'
import type { AuthUser } from '@/types/routellm'

interface AuthContextValue {
  user: AuthUser | null
  isAuthenticated: boolean
  isAdmin: boolean
  theme: 'light' | 'dark'
  toggleTheme: () => void
  login: (email: string, password: string) => Promise<void>
  switchRole: (role: AuthUser['role']) => void
  logout: () => void
}

const AuthContext = React.createContext<AuthContextValue | null>(null)

const STORAGE_USER_KEY = 'routellm_user_v2'
const STORAGE_TOKEN_KEY = 'routellm_token'
const STORAGE_THEME_KEY = 'routellm_theme_mode'

function getInitialUser(): AuthUser | null {
  try {
    const raw = localStorage.getItem(STORAGE_USER_KEY)
    if (raw) return JSON.parse(raw) as AuthUser
  } catch {
    // ignore corrupted storage
  }
  return {
    email: 'user@routellm.local',
    name: 'Standard User',
    role: 'viewer',
    tenantId: 'default',
    token: 'demo-jwt-viewer',
  }
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = React.useState<AuthUser | null>(getInitialUser)
  const [theme, setTheme] = React.useState<'light' | 'dark'>(() => {
    const saved = localStorage.getItem(STORAGE_THEME_KEY)
    return saved === 'dark' ? 'dark' : 'light'
  })

  React.useEffect(() => {
    const root = document.documentElement
    if (theme === 'dark') {
      root.classList.add('dark')
    } else {
      root.classList.remove('dark')
    }
    localStorage.setItem(STORAGE_THEME_KEY, theme)
  }, [theme])

  const toggleTheme = React.useCallback(() => {
    setTheme((prev) => (prev === 'dark' ? 'light' : 'dark'))
  }, [])

  const login = React.useCallback(async (email: string, password: string) => {
    const authenticated = await loginAdmin(email, password)
    setUser(authenticated)
    localStorage.setItem(STORAGE_USER_KEY, JSON.stringify(authenticated))
    localStorage.setItem(STORAGE_TOKEN_KEY, authenticated.token)
  }, [])

  const switchRole = React.useCallback((role: AuthUser['role']) => {
    const nextUser: AuthUser =
      role === 'admin'
        ? {
            email: 'admin@routellm.local',
            name: 'Platform Admin',
            role: 'admin',
            tenantId: 'acme-prod',
            token: `demo-jwt-admin-${Date.now()}`,
          }
        : {
            email: 'user@routellm.local',
            name: 'Standard User',
            role: 'viewer',
            tenantId: 'default',
            token: `demo-jwt-viewer-${Date.now()}`,
          }
    setUser(nextUser)
    localStorage.setItem(STORAGE_USER_KEY, JSON.stringify(nextUser))
    localStorage.setItem(STORAGE_TOKEN_KEY, nextUser.token)
  }, [])

  const logout = React.useCallback(() => {
    setUser(null)
    localStorage.removeItem(STORAGE_USER_KEY)
    localStorage.removeItem(STORAGE_TOKEN_KEY)
  }, [])

  const value = React.useMemo<AuthContextValue>(
    () => ({
      user,
      isAuthenticated: user !== null,
      isAdmin: user?.role === 'admin',
      theme,
      toggleTheme,
      login,
      switchRole,
      logout,
    }),
    [user, theme, toggleTheme, login, switchRole, logout]
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth() {
  const ctx = React.useContext(AuthContext)
  if (!ctx) {
    throw new Error('useAuth must be used inside AuthProvider')
  }
  return ctx
}
