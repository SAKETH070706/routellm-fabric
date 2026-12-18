import * as React from 'react'

export interface CoolModeOptions {
  particle?: string
  size?: number
  particleCount?: number
  speedHorz?: number
  speedUp?: number
}

interface CoolParticle {
  element: HTMLElement
  left: number
  top: number
  size: number
  speedHorz: number
  speedUp: number
  spinVal: number
  spinSpeed: number
  direction: number
}

export interface CoolModeProps {
  children: React.ReactNode
  options?: CoolModeOptions
}

const COLORS = ['#2563eb', '#38bdf8', '#6366f1', '#06b6d4', '#60a5fa']

function getOrCreateContainer(): HTMLElement {
  const id = '_coolMode_effect'
  const existing = document.getElementById(id)
  if (existing) return existing

  const container = document.createElement('div')
  container.id = id
  container.style.cssText =
    'position:fixed;left:0;top:0;height:100%;width:100%;overflow:hidden;pointer-events:none;z-index:99999'
  document.body.appendChild(container)
  return container
}

function applyCoolModeEffect(element: HTMLElement, options?: CoolModeOptions) {
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    return () => {}
  }

  const sizes = [14, 18, 22, 26]
  const limit = 35
  let particles: CoolParticle[] = []
  let autoAddParticle = false
  let mouseX = 0
  let mouseY = 0
  let rafId = 0

  const container = getOrCreateContainer()

  function generateParticle() {
    const size = options?.size ?? sizes[Math.floor(Math.random() * sizes.length)]
    const speedHorz = options?.speedHorz ?? Math.random() * 10
    const speedUp = options?.speedUp ?? Math.random() * 25
    const spinVal = Math.random() * 360
    const spinSpeed = Math.random() * 35 * (Math.random() <= 0.5 ? -1 : 1)
    const top = mouseY - size / 2
    const left = mouseX - size / 2
    const direction = Math.random() <= 0.5 ? -1 : 1

    const particle = document.createElement('div')

    if (options?.particle && options.particle !== 'circle') {
      const inner = document.createElement('div')
      inner.innerHTML = `<img src="${options.particle}" width="${size}" height="${size}" style="border-radius:50%" />`
      particle.appendChild(inner)
    } else {
      const svgNS = 'http://www.w3.org/2000/svg'
      const svg = document.createElementNS(svgNS, 'svg')
      const circle = document.createElementNS(svgNS, 'circle')
      const color = COLORS[Math.floor(Math.random() * COLORS.length)]
      circle.setAttributeNS(null, 'cx', String(size / 2))
      circle.setAttributeNS(null, 'cy', String(size / 2))
      circle.setAttributeNS(null, 'r', String(size / 2))
      circle.setAttributeNS(null, 'fill', color)
      svg.setAttributeNS(null, 'width', String(size))
      svg.setAttributeNS(null, 'height', String(size))
      svg.appendChild(circle)
      particle.appendChild(svg)
    }

    particle.style.position = 'absolute'
    particle.style.transform = `translate3d(${left}px, ${top}px, 0px) rotate(${spinVal}deg)`
    container.appendChild(particle)

    particles.push({
      direction,
      element: particle,
      left,
      size,
      speedHorz,
      speedUp,
      spinSpeed,
      spinVal,
      top,
    })
  }

  function refreshParticles() {
    particles.forEach((p) => {
      p.left -= p.speedHorz * p.direction
      p.top -= p.speedUp
      p.speedUp = Math.min(p.size, p.speedUp - 1)
      p.spinVal += p.spinSpeed

      if (p.top >= window.innerHeight + p.size) {
        particles = particles.filter((item) => item !== p)
        p.element.remove()
        return
      }

      p.element.style.transform = `translate3d(${p.left}px, ${p.top}px, 0px) rotate(${p.spinVal}deg)`
    })
  }

  function loop() {
    const maxCount = options?.particleCount ?? 15
    if (autoAddParticle && particles.length < limit) {
      for (let i = 0; i < Math.max(1, Math.round(maxCount / 4)); i++) {
        if (particles.length < limit) generateParticle()
      }
    }
    refreshParticles()
    rafId = requestAnimationFrame(loop)
  }

  rafId = requestAnimationFrame(loop)

  const updatePointer = (e: MouseEvent | TouchEvent) => {
    if ('touches' in e && e.touches.length > 0) {
      mouseX = e.touches[0].clientX
      mouseY = e.touches[0].clientY
    } else if ('clientX' in e) {
      mouseX = e.clientX
      mouseY = e.clientY
    }
  }

  const onDown = (e: MouseEvent | TouchEvent) => {
    const disabledBtn = element.querySelector('button:disabled')
    if (disabledBtn) return
    updatePointer(e)
    autoAddParticle = true
    const burst = Math.min(options?.particleCount ?? 12, limit - particles.length)
    for (let i = 0; i < burst; i++) {
      generateParticle()
    }
  }

  const onUp = () => {
    autoAddParticle = false
  }

  element.addEventListener('mousedown', onDown)
  element.addEventListener('touchstart', onDown, { passive: true })
  element.addEventListener('mousemove', updatePointer)
  element.addEventListener('touchmove', updatePointer, { passive: true })
  window.addEventListener('mouseup', onUp)
  window.addEventListener('touchend', onUp)

  return () => {
    cancelAnimationFrame(rafId)
    element.removeEventListener('mousedown', onDown)
    element.removeEventListener('touchstart', onDown)
    element.removeEventListener('mousemove', updatePointer)
    element.removeEventListener('touchmove', updatePointer)
    window.removeEventListener('mouseup', onUp)
    window.removeEventListener('touchend', onUp)
    for (const p of particles) {
      p.element.remove()
    }
    particles = []
    if (container.childElementCount === 0) {
      container.remove()
    }
  }
}

export function CoolMode({ children, options }: CoolModeProps) {
  const ref = React.useRef<HTMLDivElement>(null)

  React.useEffect(() => {
    if (!ref.current) return
    return applyCoolModeEffect(ref.current, options)
  }, [
    options?.particle,
    options?.size,
    options?.particleCount,
    options?.speedHorz,
    options?.speedUp,
  ])

  return (
    <div ref={ref} className="relative inline-flex justify-center">
      {children}
    </div>
  )
}
