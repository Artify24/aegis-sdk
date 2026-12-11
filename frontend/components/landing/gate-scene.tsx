"use client"

import { useEffect, useRef } from "react"
import * as THREE from "three"
import { EffectComposer } from "three/addons/postprocessing/EffectComposer.js"
import { OutputPass } from "three/addons/postprocessing/OutputPass.js"
import { RenderPass } from "three/addons/postprocessing/RenderPass.js"
import { UnrealBloomPass } from "three/addons/postprocessing/UnrealBloomPass.js"

/**
 * The hero’s gate. Agent tool calls travel along lanes toward one gate and slow
 * down as Aegis checks them. Routine calls pass. A risky call stops and turns
 * amber until a person approves it (lime ring: the signed receipt). A dangerous
 * call turns red and is dropped. A label follows whichever call is being
 * decided, so the motion always says what it means.
 */

const START = -19
const END = 15
const GATE_X = 0
const LANES = [-4.2, -2.8, -1.4, 0, 1.4, 2.8, 4.2]
const COUNT = 46
const HOLD_SECONDS = 2.8

type Fate = "pass" | "hold" | "block"
type Phase = "travel" | "held" | "approved" | "blocked"

interface Call {
  lane: number
  x: number
  speed: number
  fate: Fate
  phase: Phase
  t: number
  scale: number
}

const HELD_CALLS = [
  { tool: "issue_refund", detail: "$640 to order 48213" },
  { tool: "run_sql", detail: "DELETE 1,204 rows from orders" },
  { tool: "send_email", detail: "Invoice history to an outside address" },
  { tool: "stripe_payout", detail: "$2,400 to a new account" },
]
const BLOCKED_CALLS = [
  { tool: "http_get", detail: "169.254.169.254, a cloud metadata address" },
  { tool: "read_file", detail: "~/.aws/credentials" },
]

function cssColor(name: string, fallback: string) {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return new THREE.Color(v || fallback)
}

const gateVertex = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`

// A light curtain: faint body, bright edges, a scan line, and up to four
// ripples where calls touch it (xy = position on the gate, z = age, w = kind).
const gateFragment = /* glsl */ `
  uniform float uTime;
  uniform vec3 uBase;
  uniform vec3 uPass;
  uniform vec3 uHeld;
  uniform vec3 uBlocked;
  uniform vec3 uSignal;
  uniform vec4 uRipples[4];
  varying vec2 vUv;

  void main() {
    float edgeX = smoothstep(0.0, 0.02, vUv.x) * (1.0 - smoothstep(0.98, 1.0, vUv.x));
    float rim = 1.0 - smoothstep(0.0, 0.012, min(vUv.x, 1.0 - vUv.x));
    float fadeY = smoothstep(0.0, 0.12, vUv.y) * (1.0 - smoothstep(0.7, 1.0, vUv.y));
    float scan = smoothstep(0.03, 0.0, abs(fract(vUv.y - uTime * 0.12) - 0.5)) * 0.35;
    vec3 col = uBase;
    float a = (0.018 + scan * 0.12) * fadeY * edgeX + rim * 0.45 * fadeY;

    for (int i = 0; i < 4; i++) {
      vec4 r = uRipples[i];
      if (r.z < 0.0) continue;
      vec2 d = (vUv - r.xy) * vec2(3.2, 1.0);
      float dist = length(d);
      float radius = r.z * 0.55;
      float ring = smoothstep(0.05, 0.0, abs(dist - radius)) * (1.0 - smoothstep(0.0, 1.2, r.z));
      float glow = (1.0 - smoothstep(0.0, 0.18, dist)) * (1.0 - smoothstep(0.0, 0.8, r.z));
      vec3 rc = r.w < 0.5 ? uPass : (r.w < 1.5 ? uHeld : (r.w < 2.5 ? uBlocked : uSignal));
      float k = ring * 0.9 + glow * 0.6;
      col = mix(col, rc, clamp(k * 1.4, 0.0, 1.0));
      a += k * (r.w < 0.5 ? 0.12 : 0.9);
    }
    if (a < 0.003) discard;
    gl_FragColor = vec4(col, a);
  }
`

const laneFragment = /* glsl */ `
  uniform vec3 uColor;
  uniform float uAlpha;
  varying vec2 vUv;
  void main() {
    float ends = smoothstep(0.0, 0.3, vUv.x) * (1.0 - smoothstep(0.75, 1.0, vUv.x));
    float a = uAlpha * ends;
    if (a < 0.003) discard;
    gl_FragColor = vec4(uColor, a);
  }
`

export default function GateScene({ className }: { className?: string }) {
  const mount = useRef<HTMLDivElement>(null)
  const label = useRef<HTMLDivElement>(null)
  const labelTool = useRef<HTMLSpanElement>(null)
  const labelDetail = useRef<HTMLSpanElement>(null)
  const labelState = useRef<HTMLSpanElement>(null)

  useEffect(() => {
    const host = mount.current
    if (!host) return
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches

    let renderer: THREE.WebGLRenderer
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, powerPreference: "high-performance" })
    } catch {
      return // no WebGL: the stage keeps its flat colour and the copy still reads
    }
    let pixelRatio = Math.min(window.devicePixelRatio, 1.5)
    renderer.setPixelRatio(pixelRatio)
    renderer.outputColorSpace = THREE.SRGBColorSpace
    renderer.domElement.style.display = "block"
    host.appendChild(renderer.domElement)

    const scene = new THREE.Scene()
    const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 80)
    const lookAt = new THREE.Vector3(0.6, 0.9, 0)

    // Colours follow the theme tokens.
    const colors = {
      bg: new THREE.Color(),
      neutral: new THREE.Color("#8c9286"),
      pass: new THREE.Color("#e6e9e1"),
      held: new THREE.Color(),
      blocked: new THREE.Color(),
      signal: new THREE.Color(),
    }
    const readColors = () => {
      colors.bg.copy(cssColor("--rail", "#111310"))
      colors.held.copy(cssColor("--held", "#f5b544"))
      colors.blocked.copy(cssColor("--blocked", "#e5484d"))
      colors.signal.copy(cssColor("--signal", "#d6f26b"))
      scene.background = colors.bg
      scene.fog = new THREE.Fog(colors.bg, 16, 34)
    }
    readColors()

    // Lanes on the floor.
    const laneMat = new THREE.ShaderMaterial({
      vertexShader: gateVertex,
      fragmentShader: laneFragment,
      uniforms: { uColor: { value: new THREE.Color("#f2f3ef") }, uAlpha: { value: 0.16 } },
      transparent: true,
      depthWrite: false,
    })
    const laneGeo = new THREE.PlaneGeometry(END - START, 0.025)
    for (const z of LANES) {
      const lane = new THREE.Mesh(laneGeo, laneMat)
      lane.rotation.x = -Math.PI / 2
      lane.position.set((START + END) / 2, -0.2, z)
      scene.add(lane)
    }

    // The gate: a light curtain across every lane, with a thin frame.
    const span = LANES[LANES.length - 1] - LANES[0] + 2.4
    const gateH = 3.6
    const ripples = Array.from({ length: 4 }, () => new THREE.Vector4(0, 0, -1, 0))
    const gateMat = new THREE.ShaderMaterial({
      vertexShader: gateVertex,
      fragmentShader: gateFragment,
      uniforms: {
        uTime: { value: 0 },
        uBase: { value: new THREE.Color("#b8bdb2") },
        uPass: { value: colors.pass },
        uHeld: { value: colors.held },
        uBlocked: { value: colors.blocked },
        uSignal: { value: colors.signal },
        uRipples: { value: ripples },
      },
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      blending: THREE.AdditiveBlending,
    })
    const gate = new THREE.Mesh(new THREE.PlaneGeometry(span, gateH), gateMat)
    gate.rotation.y = Math.PI / 2
    gate.position.set(GATE_X, gateH / 2 - 0.2, 0)
    scene.add(gate)

    const postMat = new THREE.MeshBasicMaterial({ color: "#6f7569" })
    for (const z of [LANES[0] - 1.2, LANES[LANES.length - 1] + 1.2]) {
      const post = new THREE.Mesh(new THREE.BoxGeometry(0.035, gateH + 0.2, 0.035), postMat)
      post.position.set(GATE_X, gateH / 2 - 0.2, z)
      scene.add(post)
      const cap = new THREE.Mesh(new THREE.SphereGeometry(0.06, 16, 16), new THREE.MeshBasicMaterial({ color: colors.signal }))
      cap.position.set(GATE_X, gateH, z)
      scene.add(cap)
    }

    // Calls: one instanced capsule each, lying along its lane.
    const capsule = new THREE.CapsuleGeometry(0.1, 0.42, 6, 14)
    capsule.rotateZ(Math.PI / 2)
    const callMat = new THREE.MeshBasicMaterial({ color: 0xffffff })
    const calls = new THREE.InstancedMesh(capsule, callMat, COUNT)
    calls.instanceMatrix.setUsage(THREE.DynamicDrawUsage)
    scene.add(calls)

    // Rings: the held pulse and the approve / block bursts.
    const ringGeo = new THREE.RingGeometry(0.42, 0.5, 48)
    const makeRing = () => {
      const m = new THREE.Mesh(
        ringGeo,
        new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0, depthWrite: false, side: THREE.DoubleSide })
      )
      m.rotation.y = Math.PI / 2
      scene.add(m)
      return m
    }
    const holdRing = makeRing()
    const bursts = Array.from({ length: 4 }, () => ({ mesh: makeRing(), t: -1, color: new THREE.Color() }))

    const rand = (a: number, b: number) => a + Math.random() * (b - a)
    let holdBudget = 2.5 // seconds until the next call may be held
    let blockBudget = 6
    const pickFate = (): Fate => (Math.random() < 0.22 ? "hold" : Math.random() < 0.08 ? "block" : "pass")
    const list: Call[] = Array.from({ length: COUNT }, () => ({
      lane: LANES[Math.floor(Math.random() * LANES.length)],
      x: rand(START, END),
      speed: rand(1.6, 2.6),
      fate: "pass",
      phase: "travel",
      t: 0,
      scale: 1,
    }))
    // Calls already past the gate keep going; the rest get a fate.
    for (const c of list) if (c.x < GATE_X - 1) c.fate = pickFate()

    let rippleIndex = 0
    const ripple = (c: Call, kind: number) => {
      const r = ripples[rippleIndex++ % ripples.length]
      const u = (c.lane - LANES[0] + 1.2) / span
      r.set(1 - u, (0.2 + 0.2) / gateH, 0, kind)
    }
    let burstIndex = 0
    const burst = (c: Call, color: THREE.Color) => {
      const b = bursts[burstIndex++ % bursts.length]
      b.t = 0
      b.color.copy(color)
      b.mesh.position.set(GATE_X + 0.02, 0.2, c.lane)
    }

    // Label that follows the call being decided.
    let labelCall: Call | null = null
    let labelHold = 0
    // Where the label points: the call while it waits, then a fixed spot at the gate,
    // so the card never slides across the post as the approved call drives off.
    let anchorX = 0
    let anchorLane = 0
    let followCall = true
    let lx = -1
    let ly = -1
    let swapTimer = 0
    let heldPick = 0
    let blockedPick = 0
    const showLabel = (c: Call, kind: "held" | "approved" | "blocked") => {
      labelCall = c
      const el = label.current
      if (!el || !labelTool.current || !labelDetail.current || !labelState.current) return
      if (kind === "blocked") {
        const item = BLOCKED_CALLS[blockedPick++ % BLOCKED_CALLS.length]
        labelTool.current.textContent = item.tool
        labelDetail.current.textContent = item.detail
      } else if (kind === "held") {
        const item = HELD_CALLS[heldPick++ % HELD_CALLS.length]
        labelTool.current.textContent = item.tool
        labelDetail.current.textContent = item.detail
      }
      const text =
        kind === "held" ? "Waiting for a person" : kind === "approved" ? "Approved by Dana, receipt signed" : "Blocked by Aegis"
      const stateEl = labelState.current
      window.clearTimeout(swapTimer)
      if (kind === "approved" && el.style.opacity === "1") {
        // Same card, new state: dip the line out, swap it, bring it back.
        stateEl.style.opacity = "0"
        swapTimer = window.setTimeout(() => {
          stateEl.textContent = text
          el.dataset.kind = kind
          stateEl.style.opacity = "1"
        }, 160)
      } else {
        stateEl.textContent = text
        stateEl.style.opacity = "1"
        el.dataset.kind = kind
        lx = -1 // a new card starts where its call is, no glide in from the last one
      }
      anchorX = c.x
      anchorLane = c.lane
      followCall = kind === "held"
      el.style.opacity = "1"
      labelHold = kind === "held" ? Infinity : kind === "approved" ? 2.2 : 1.6
    }

    const matrix = new THREE.Matrix4()
    const quat = new THREE.Quaternion()
    const scaleV = new THREE.Vector3()
    const posV = new THREE.Vector3()
    const tmp = new THREE.Color()
    const projected = new THREE.Vector3()

    let width = 1
    let height = 1
    const composer = new EffectComposer(renderer)
    composer.addPass(new RenderPass(scene, camera))
    const bloom = new UnrealBloomPass(new THREE.Vector2(1, 1), 0.7, 0.45, 0.72)
    composer.addPass(bloom)
    composer.addPass(new OutputPass())

    const resize = () => {
      width = Math.max(1, host.clientWidth)
      height = Math.max(1, host.clientHeight)
      renderer.setSize(width, height, false)
      renderer.domElement.style.width = "100%"
      renderer.domElement.style.height = "100%"
      composer.setPixelRatio(pixelRatio)
      composer.setSize(width, height)
      camera.aspect = width / height
      // Push the gate right on wide screens (copy sits left) and down on narrow ones (copy sits on top).
      const wide = width / height > 1.1
      camera.setViewOffset(width, height, wide ? -width * 0.2 : 0, wide ? 0 : -height * 0.3, width, height)
      camera.fov = wide ? 26 : 40
      camera.updateProjectionMatrix()
    }
    resize()
    const ro = new ResizeObserver(resize)
    ro.observe(host)

    const pointer = { x: 0, y: 0, tx: 0, ty: 0 }
    const onPointer = (e: PointerEvent) => {
      pointer.tx = (e.clientX / window.innerWidth - 0.5) * 2
      pointer.ty = (e.clientY / window.innerHeight - 0.5) * 2
    }
    window.addEventListener("pointermove", onPointer, { passive: true })

    const setCall = (i: number, c: Call) => {
      posV.set(c.x, 0.2, c.lane)
      scaleV.setScalar(c.scale)
      matrix.compose(posV, quat, scaleV)
      calls.setMatrixAt(i, matrix)

      let col = colors.neutral
      if (c.phase === "held") col = colors.held
      else if (c.phase === "blocked") col = colors.blocked
      else if (c.phase === "approved") col = colors.signal
      tmp.copy(col)
      // Fade into the stage after the gate.
      if (c.x > GATE_X) tmp.lerp(colors.bg, THREE.MathUtils.smoothstep(c.x, GATE_X + 3, END - 1))
      if (c.phase === "travel" && c.x > GATE_X && c.x < GATE_X + 1.6) tmp.lerp(colors.pass, 1 - (c.x - GATE_X) / 1.6)
      calls.setColorAt(i, tmp)
    }

    const step = (dt: number, time: number) => {
      holdBudget -= dt
      blockBudget -= dt
      let anyHeld = false
      for (const c of list) if (c.phase === "held") anyHeld = true

      list.forEach((c, i) => {
        if (c.phase === "travel" || c.phase === "approved") {
          // Calls slow down at the gate while Aegis checks them.
          const near = Math.exp(-((c.x - GATE_X + 0.4) ** 2) / 1.4)
          const before = c.x
          // An approved call pulls away from a standstill rather than jumping to speed.
          const launch = c.phase === "approved" ? THREE.MathUtils.smoothstep(c.t, 0, 0.9) : 1
          c.x += c.speed * dt * (1 - 0.6 * near) * Math.max(0.05, launch)
          if (c.phase === "approved") {
            c.t += dt
            if (c.t > 1.4) c.phase = "travel"
          }
          if (before < GATE_X - 0.4 && c.x >= GATE_X - 0.4 && c.phase === "travel") {
            if (c.fate === "hold" && !anyHeld && holdBudget <= 0 && labelHold <= 0) {
              c.phase = "held"
              c.t = 0
              c.x = GATE_X - 0.4
              anyHeld = true
              ripple(c, 1)
              showLabel(c, "held")
            } else if (c.fate === "block" && blockBudget <= 0 && !anyHeld && labelHold <= 0) {
              c.phase = "blocked"
              c.t = 0
              c.x = GATE_X - 0.4
              blockBudget = rand(7, 11)
              ripple(c, 2)
              burst(c, colors.blocked)
              showLabel(c, "blocked")
            } else {
              ripple(c, 0)
            }
          }
          if (c.x > END) {
            c.x = START - rand(0, 4)
            c.lane = LANES[Math.floor(Math.random() * LANES.length)]
            c.speed = rand(1.6, 2.6)
            c.fate = pickFate()
            c.phase = "travel"
            c.scale = 1
          }
        } else if (c.phase === "held") {
          c.t += dt
          c.scale = 1 + 0.08 * Math.sin(time * 5)
          if (c.t > HOLD_SECONDS) {
            c.phase = "approved"
            c.t = 0
            c.scale = 1
            holdBudget = rand(3.5, 6)
            ripple(c, 3)
            burst(c, colors.signal)
            showLabel(c, "approved")
          }
        } else if (c.phase === "blocked") {
          c.t += dt
          c.scale = Math.max(0, 1 - c.t / 0.9)
          if (c.t > 1.1) {
            c.x = START - rand(0, 4)
            c.phase = "travel"
            c.fate = pickFate()
            c.scale = 1
          }
        }
        setCall(i, c)
      })
      calls.instanceMatrix.needsUpdate = true
      if (calls.instanceColor) calls.instanceColor.needsUpdate = true

      // Ripples age; the held ring pulses on the held call.
      for (const r of ripples) if (r.z >= 0) r.z = r.z > 1.6 ? -1 : r.z + dt
      const held = list.find((c) => c.phase === "held")
      const holdMat = holdRing.material as THREE.MeshBasicMaterial
      if (held) {
        holdRing.position.set(GATE_X + 0.02, 0.2, held.lane)
        holdRing.scale.setScalar(1 + 0.25 * (0.5 + 0.5 * Math.sin(time * 4)))
        holdMat.color.copy(colors.held)
        holdMat.opacity = 0.9
      } else holdMat.opacity = Math.max(0, holdMat.opacity - dt * 4)
      for (const b of bursts) {
        const m = b.mesh.material as THREE.MeshBasicMaterial
        if (b.t < 0) {
          m.opacity = 0
          continue
        }
        b.t += dt
        b.mesh.scale.setScalar(1 + b.t * 3.2)
        m.color.copy(b.color)
        m.opacity = Math.max(0, 1 - b.t / 0.9)
        if (b.t > 0.9) b.t = -1
      }

      // Label follows its call, then fades.
      const el = label.current
      if (el && labelCall) {
        labelHold -= dt
        if (followCall) {
          anchorX = labelCall.x
          anchorLane = labelCall.lane
        }
        projected.set(anchorX, 0.2, anchorLane).project(camera)
        const tx = (projected.x * 0.5 + 0.5) * width
        const ty = (-projected.y * 0.5 + 0.5) * height
        // Ease toward the target so camera drift never makes the card twitch.
        const k = lx < 0 ? 1 : 1 - Math.exp(-dt * 14)
        lx = lx < 0 ? tx : lx + (tx - lx) * k
        ly = ly < 0 ? ty : ly + (ty - ly) * k
        el.style.transform = `translate3d(${lx.toFixed(1)}px, ${ly.toFixed(1)}px, 0) translate(-50%, calc(-100% - 22px))`
        if (labelHold <= 0) {
          el.style.opacity = "0"
          labelCall = null
        }
      }
      gateMat.uniforms.uTime.value = time
    }

    const scroll = { p: 0 }
    const updateCamera = () => {
      pointer.x += (pointer.tx - pointer.x) * 0.04
      pointer.y += (pointer.ty - pointer.y) * 0.04
      const rect = host.getBoundingClientRect()
      scroll.p = THREE.MathUtils.clamp(-rect.top / Math.max(1, rect.height), 0, 1)
      camera.position.set(-9.6 + pointer.x * 1.1 + scroll.p * 3, 4.9 - pointer.y * 0.6 - scroll.p * 1.6, 16.6 - scroll.p * 4)
      camera.lookAt(lookAt)
      camera.updateMatrixWorld()
    }

    let raf = 0
    let slow = 0
    let last = performance.now()
    let running = false
    const frame = (now: number) => {
      const dt = Math.min(0.05, (now - last) / 1000)
      last = now
      step(dt, now / 1000)
      updateCamera()
      composer.render()
      // If the GPU can't keep up, drop to 1x pixels once instead of stuttering.
      slow = dt > 0.024 ? slow + 1 : Math.max(0, slow - 1)
      if (slow > 45 && pixelRatio > 1) {
        pixelRatio = 1
        renderer.setPixelRatio(1)
        resize()
      }
      raf = requestAnimationFrame(frame)
    }
    const start = () => {
      if (running || reduced) return
      running = true
      last = performance.now()
      raf = requestAnimationFrame(frame)
    }
    const stop = () => {
      running = false
      cancelAnimationFrame(raf)
    }

    if (reduced) {
      // One still frame: a held call waiting at the gate, labelled.
      const c = list[0]
      c.lane = LANES[3]
      c.x = GATE_X - 0.4
      c.phase = "held"
      holdBudget = 0
      updateCamera()
      for (let i = 0; i < 4; i++) step(0.016, 1)
      showLabel(c, "held")
      step(0.016, 1)
      composer.render()
    }

    const io = new IntersectionObserver(([entry]) => (entry.isIntersecting && !document.hidden ? start() : stop()), {
      threshold: 0,
    })
    io.observe(host)
    const onVisibility = () => (document.hidden ? stop() : start())
    document.addEventListener("visibilitychange", onVisibility)

    const themeObserver = new MutationObserver(() => {
      readColors()
      if (reduced) composer.render()
    })
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] })

    return () => {
      window.clearTimeout(swapTimer)
      stop()
      io.disconnect()
      ro.disconnect()
      themeObserver.disconnect()
      document.removeEventListener("visibilitychange", onVisibility)
      window.removeEventListener("pointermove", onPointer)
      composer.dispose()
      scene.traverse((o) => {
        const mesh = o as THREE.Mesh
        mesh.geometry?.dispose()
        const mat = mesh.material as THREE.Material | THREE.Material[] | undefined
        if (Array.isArray(mat)) mat.forEach((m) => m.dispose())
        else mat?.dispose()
      })
      renderer.dispose()
      renderer.domElement.remove()
    }
  }, [])

  return (
    <div className={className}>
      <div ref={mount} className="absolute inset-0" />
      <div
        ref={label}
        aria-hidden="true"
        data-kind="held"
        className="gate-label pointer-events-none absolute top-0 left-0 flex max-w-[17rem] flex-col gap-1 rounded-[12px] bg-[rgb(17_19_16/0.92)] px-3 py-2 text-[var(--rail-icon-hover)] opacity-0 ring-1 ring-[rgb(242_243_239/0.14)] transition-opacity duration-[400ms] ease-out will-change-transform"
      >
        <span className="flex items-center gap-2">
          <span className="gate-dot size-2 shrink-0 rounded-full" />
          <span ref={labelTool} className="font-mono text-[0.8125rem]">
            issue_refund
          </span>
        </span>
        <span ref={labelDetail} className="text-xs text-[var(--rail-icon)]">
          $640 to order 48213
        </span>
        <span ref={labelState} className="gate-state text-xs font-medium transition-opacity duration-150">
          Waiting for a person
        </span>
      </div>
    </div>
  )
}
