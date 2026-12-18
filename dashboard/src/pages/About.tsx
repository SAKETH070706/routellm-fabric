import { Link } from 'react-router-dom'
import { ArrowRight, Sparkles } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { GridPulse } from '@/components/ui/grid-pulse'
import { ShimmerButton } from '@/components/dashboard/MagicPrimitives'

const guard =
  '[text-shadow:0_0_6px_var(--color-background),0_0_14px_var(--color-background),0_0_30px_var(--color-background),0_0_52px_var(--color-background)]'

export default function About() {
  return (
    <section className="relative flex min-h-[calc(100vh-7.5rem)] w-full items-center overflow-hidden rounded-2xl border bg-background">
      <GridPulse />

      <div className="relative z-10 mx-auto w-full max-w-5xl px-6 py-16 sm:px-10">
        <div className="inline-flex items-center gap-2 rounded-full border bg-background/85 px-3 py-1 text-xs font-medium text-primary backdrop-blur">
          <Sparkles className="size-3.5" />
          RouteLLM Fabric
        </div>

        <h1
          className={`mt-6 text-[clamp(44px,8vw,96px)] font-semibold leading-[0.95] tracking-[-0.04em] text-foreground ${guard}`}
        >
          route smart.
          <br />
          <span className="text-primary">pay less.</span>
        </h1>

        <p
          data-grid-avoid
          className={`mt-6 max-w-[44ch] text-[clamp(15px,1.4vw,19px)] leading-relaxed text-muted-foreground ${guard}`}
        >
          OpenAI-compatible LLM routing across Groq, Gemini, and OpenRouter with built-in privacy
          guardrails and real-time cost observability.
        </p>

        <div className="mt-8 flex flex-wrap items-center gap-3">
          <Link to="/playground">
            <ShimmerButton className="h-10 rounded-full px-6 text-sm font-medium">
              Open Chat
              <ArrowRight className="size-4" />
            </ShimmerButton>
          </Link>
          <Link to="/overview">
            <Button
              variant="outline"
              className="h-10 rounded-full bg-background/85 px-6 text-sm backdrop-blur"
            >
              View Overview
            </Button>
          </Link>
        </div>

        <div
          data-grid-avoid
          className={`mt-12 flex flex-wrap gap-x-8 gap-y-2 text-xs font-medium text-muted-foreground ${guard}`}
        >
          <span>Economy · Balanced · Quality · Realtime</span>
          <span>PII Redaction &amp; Local-Only Enforcement</span>
          <span>Bounded &le;3-Hop Fallback</span>
        </div>
      </div>
    </section>
  )
}
