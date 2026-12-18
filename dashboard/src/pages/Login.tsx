import * as React from 'react'
import { useNavigate } from 'react-router-dom'
import { Shield, Sparkles } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { ShimmerButton, ShineBorder } from '@/components/dashboard/MagicPrimitives'
import { useAuth } from '@/context/AuthContext'

export default function Login() {
  const { login } = useAuth()
  const navigate = useNavigate()
  const [email, setEmail] = React.useState('admin@routellm.local')
  const [password, setPassword] = React.useState('demo-password')
  const [loading, setLoading] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)
  const glowRef = React.useRef<HTMLDivElement>(null)

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    setLoading(true)
    try {
      await login(email, password)
      navigate(email.toLowerCase().includes('admin') ? '/overview' : '/about')
    } catch {
      setError('Authentication failed. Check credentials and retry.')
    } finally {
      setLoading(false)
    }
  }

  const signInPreset = async (presetEmail: string) => {
    setEmail(presetEmail)
    setLoading(true)
    try {
      await login(presetEmail, 'demo-password')
      navigate(presetEmail.toLowerCase().includes('admin') ? '/overview' : '/about')
    } finally {
      setLoading(false)
    }
  }

  const handleMouseMove = (e: React.MouseEvent<HTMLDivElement>) => {
    const el = glowRef.current
    if (!el) return
    const rect = e.currentTarget.getBoundingClientRect()
    const x = ((e.clientX - rect.left) / rect.width) * 100
    const y = ((e.clientY - rect.top) / rect.height) * 100
    el.style.background = `radial-gradient(560px circle at ${x}% ${y}%, oklch(0.55 0.18 258 / 0.14), transparent 65%)`
  }

  return (
    <div
      onMouseMove={handleMouseMove}
      className="relative flex min-h-screen items-center justify-center overflow-hidden bg-background p-4"
    >
      <div aria-hidden="true" className="login-dot-grid pointer-events-none absolute inset-0 opacity-60" />
      <div
        ref={glowRef}
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 transition-opacity duration-300"
        style={{
          background:
            'radial-gradient(560px circle at 50% 40%, oklch(0.55 0.18 258 / 0.14), transparent 65%)',
        }}
      />
      <div
        aria-hidden="true"
        className="animate-login-float pointer-events-none absolute -top-24 left-1/2 size-96 -translate-x-1/2 rounded-full bg-primary/10 blur-3xl"
      />

      <div className="animate-page-enter relative z-10 w-full max-w-md">
        <ShineBorder tone="primary">
          <Card className="border-0 shadow-lg ring-0">
            <CardHeader className="space-y-2 text-center">
              <div className="mx-auto flex size-11 items-center justify-center rounded-xl bg-primary text-primary-foreground shadow-sm">
                <Sparkles className="size-5" />
              </div>
              <CardTitle className="text-xl tracking-tight">RouteLLM Fabric</CardTitle>
              <CardDescription>
                Sign in with JWT admin or viewer credentials to access the gateway control plane
              </CardDescription>
            </CardHeader>

            <CardContent className="space-y-5">
              <form onSubmit={handleSubmit} className="space-y-4">
                <div className="space-y-1.5">
                  <Label htmlFor="login-email">Email</Label>
                  <Input
                    id="login-email"
                    type="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="admin@routellm.local"
                  />
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="login-password">Password</Label>
                  <Input
                    id="login-password"
                    type="password"
                    required
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                  />
                </div>

                {error && <p className="text-xs text-destructive">{error}</p>}

                <ShimmerButton type="submit" disabled={loading} className="w-full">
                  {loading ? 'Signing in...' : 'Sign In'}
                </ShimmerButton>
              </form>

              <div className="space-y-2 border-t pt-4">
                <p className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
                  <Shield className="size-3.5" />
                  Quick Demo Roles
                </p>
                <div className="grid grid-cols-2 gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={loading}
                    onClick={() => signInPreset('user@routellm.local')}
                  >
                    User (Chat &amp; Overview)
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={loading}
                    onClick={() => signInPreset('admin@routellm.local')}
                  >
                    Admin Setup
                  </Button>
                </div>
              </div>
            </CardContent>
          </Card>
        </ShineBorder>
      </div>
    </div>
  )
}
