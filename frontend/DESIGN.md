---
name: Aegis
kind: software (developer security tool)
modes: [light, dark]
colors:
  light:
    canvas: "#F2F3EF"      # page floor, cool stone
    surface: "#FFFFFF"     # cards, panels
    surface-2: "#F7F8F5"   # inset rows, code, table headers
    ink: "#111310"         # headlines, primary button fill, icon rail
    body: "#3B3F38"        # running text
    muted: "#656A60"       # secondary text (4.9:1 on canvas)
    hairline: "#E3E5DF"    # borders, dividers
    hairline-strong: "#D3D6CE"
    signal: "#D6F26B"      # lime: approved, signed, live, active nav. Fill only, ink text on it
    signal-ink: "#111310"
    held: "#F5B544"        # amber dot / bar
    held-tint: "#FCEBC4"
    held-ink: "#7A4E00"    # 6.0:1 on held-tint
    blocked: "#E5484D"     # red dot / bar
    blocked-tint: "#FBDDDD"
    blocked-ink: "#A61E24" # 6.2:1 on blocked-tint
  dark:
    canvas: "#0D0F0C"
    surface: "#151813"
    surface-2: "#1C1F1A"
    ink: "#F1F3EC"
    body: "#C3C8BC"
    muted: "#8A9083"       # 5.5:1 on surface
    hairline: "#262A23"
    hairline-strong: "#343930"
    signal: "#D6F26B"
    signal-ink: "#111310"
    held: "#F5B544"
    held-tint: "rgba(245,181,68,0.14)"
    held-ink: "#F7C766"
    blocked: "#F0565B"
    blocked-tint: "rgba(229,72,77,0.16)"
    blocked-ink: "#FF8D90"
typography:
  display: "Instrument Sans (landing page and wordmark only)"
  sans: "Inter (variable, opsz axis): dashboard and account pages"
  mono: "JetBrains Mono"
rounded:
  menu-item: 8px
  control: 10px     # inputs, selects, tabs, segmented controls
  card: 16px
  panel: 20px       # hero product frame, dialogs, sheets
  pill: 9999px      # buttons, chips, badges, the icon rail
---

# Aegis design system

Aegis checks every tool call an AI agent makes. Most calls are routine and pass; a few wait for a person; a few are blocked. The interface follows the same shape: **quiet when fine, loud only when held or blocked.**

## Principles

1. **Allowed is neutral.** A call that ran gets no colour: grey dot, plain text. Colour is spent on the exceptions only: amber for held, red for blocked, lime for a decision a person signed. Never colour a "success" green.
2. **Lime is a signal, not a theme.** Lime appears as a fill with ink text on: approved and signed states, the live indicator, the active item in the icon rail, the decision line highlight. Never as text colour on a light canvas, never as a gradient, never on large areas.
3. **Proof looks like proof.** IDs, hashes, signatures, timestamps and code are set in JetBrains Mono. Nothing else is. Receipts look like receipts: perforated edge, fields in mono, signature block at the foot.
4. **Two voices, kept apart.** The landing page speaks in Instrument Sans (headlines at 500, tight tracking). The product (dashboard, sign-in, settings) speaks only in Inter, the same everywhere. No stretched widths, no light display weights, no serif.
5. **Hairlines before shadows.** Cards sit on the canvas with a 1px hairline. Only floating layers (popovers, the hero product card, dialogs) get a shadow.

## Colour roles

| Role | Light | Dark | Use |
|---|---|---|---|
| canvas | #F2F3EF | #0D0F0C | page floor |
| surface | #FFFFFF | #151813 | cards, tables, panels |
| surface-2 | #F7F8F5 | #1C1F1A | inset rows, code blocks, table head |
| ink | #111310 | #F1F3EC | headlines, primary button, rail (light) |
| body | #3B3F38 | #C3C8BC | running text |
| muted | #656A60 | #8A9083 | secondary text, axis labels |
| hairline | #E3E5DF | #262A23 | borders |
| signal | #D6F26B | #D6F26B | approved / signed / live / active |
| held | #F5B544 + tint #FCEBC4, ink #7A4E00 | #F5B544, ink #F7C766 | waiting for a person |
| blocked | #E5484D + tint #FBDDDD, ink #A61E24 | #F0565B, ink #FF8D90 | refused |

Outcome mapping (from `ExecutionOutcome`):

| Outcome | Tone | Chip |
|---|---|---|
| SUCCESS | neutral | "Ran" |
| APPROVAL_REQUIRED, PENDING (held) | held | "Held" |
| SECURITY_BLOCK, POLICY_VIOLATION, APPROVAL_DENIED, KILLED | blocked | "Blocked", "Policy", "Denied", "Killed" |
| APPROVAL_EXPIRED, CANCELLED | neutral-muted | "Expired", "Cancelled" |
| FAILED | blocked-ink text on neutral chip | "Failed" |
| approved approval with receipt | signal | "Signed" |

## Typography

| Token | Family | Size | Weight | Line height | Tracking | Where |
|---|---|---|---|---|---|---|
| display-xl (hero h1) | Instrument Sans | clamp(44px, 4.6vw + 14px, 90px) | 500 | 0.98 | -0.03em | landing |
| display-lg (section h2) | Instrument Sans | clamp(34px, 2.6vw + 13px, 56px) | 500 | 1.04 | -0.026em | landing |
| display-md (page title) | Inter | clamp(24px, 0.9vw + 15px, 30px) | 600 | 1.15 | -0.025em | product |
| metric (dashboard numbers) | Inter | 36px | 500 | 1 | -0.035em, tabular-nums | product |
| title | inherits | 17px | 600 | 1.3 | -0.015em | both |
| body-lg | inherits | 19px | 400 | 1.5 | -0.011em | both |
| body | inherits | 15px | 400 | 1.55 | -0.006em | both |
| small | inherits | 13px | 450 | 1.45 | 0 | both |
| mono | JetBrains Mono | 12.8px | 400 | 1.6 | -0.01em, no ligatures | both |

"inherits" means Instrument Sans inside the landing page's `.marketing` wrapper and Inter everywhere else.

Line length under 70ch for running text. Sentence case everywhere. No all-caps labels, no eyebrow labels above headings.

## Layout

- Landing: content max 1240px, side gutters clamp(20px, 4vw, 56px), equal left and right edges. Left-aligned text. One section per screen: each section is 1 or 2 screens tall at 1440x900.
- Dashboard: icon rail (pill, 64px wide) floating on the canvas at the left, content column with 32px gutters, cards on a 12-column grid with 16px gaps. Tables full-bleed inside their card.
- Breakpoints checked: 1440, 1024, 768, 390.

## Shapes and elevation

- Radius hierarchy: menu item 8, control 10, card 16, panel 20, pill for buttons, chips and the rail. Nothing else.
- Floating shadow: `0 1px 2px rgb(17 19 16 / 0.06), 0 16px 40px -12px rgb(17 19 16 / 0.18)`. Dark mode uses a hairline-strong border instead of a visible shadow.
- Focus: 2px solid ink (light) / bone (dark) outline, 2px offset, on every interactive element.

## Components

- **Buttons:** pill. Primary = ink fill, canvas text. Secondary = surface fill + hairline. Ghost for toolbars. Hover lifts 1px; press scales to 0.98. Labels are a verb and an object ("Create a project", "Approve call").
- **Chips:** pill, 24px tall, dot + label. Tones from the outcome table.
- **Cards:** surface, hairline, radius 16, padding 20-24. No nested cards.
- **Decision line chart:** every tool call is a dot. x = time, y = risk score (0-1). A single horizontal rule marks where a call needs a person. Dots under the line are neutral grey, held amber, blocked red. The line is ink with a lime tick where a person signed. Dot colours meet 3:1 against the card: neutral #8E9488 light / #6B7166 dark; held is #F5B544 with a #A86F08 ring in light mode; blocked #E5484D. Shape carries the state too: neutral dots are smallest, held dots are rings, blocked dots are largest.
- **Receipt:** surface card with a perforated top edge (radial-gradient mask), fields as label / mono value rows, Ed25519 signature block at the foot.
- **Icon rail:** ink pill in light mode, surface-2 pill in dark; icons muted; active item is a lime circle with ink icon; a held count shows as an amber dot.

## Motion

- Libraries: GSAP (+ ScrollTrigger, SplitText via @gsap/react `useGSAP`), Lenis on the landing page only (synced to the GSAP ticker), Three.js for the hero field only, React Bits for text effects.
- The hero enters once on load. Two scroll moments on the landing page, no more: the decision line filling in, and the five-checks sequence. No fade-in on every section.
- Hover: linked cards lift 2px; buttons step and press; underlines draw.
- Dashboard: no scroll animation. Metrics count up once. New live rows slide in. Status chips cross-fade on change.
- `prefers-reduced-motion: reduce`: no Lenis, no pin or scrub (final states shown), no text scramble, WebGL renders one still frame.

## Dashboard screen patterns

- Cards are `rounded-[16px] bg-surface ring-1 ring-hairline`, padded `p-5 sm:p-6`, with an h2 in `type-title`. Fields inside dialogs and cards use `border-hairline-strong bg-surface dark:bg-surface`.
- Lists with a switch (Rules) are grid rows with a header row; the status chip drops under the text on phones.
- Destructive actions are admin or owner only. Deleting a project or workspace asks the person to type its name; deleting a rule asks once.
- One-time secrets (API key, authenticator key, recovery codes) are shown once with a copy button that takes focus.
- Settings is one column, `max-w-3xl`: Profile, Two-step sign-in, Workspace, Single sign-on (admin), Appearance, Sign out.
- Auth pages sit on the canvas beside a dark panel (`--rail`) on wide screens; the panel hides below `lg`.
- A disabled button that had focus loses it. Keep the field that comes next in the flow enabled, or send focus back to it on error.

## Hero

- A dark inset stage (`--rail`, radius 28) under the nav holds the gate scene (`components/landing/gate-scene.tsx`, Three.js with bloom). Calls slow at the gate; routine ones pass grey, risky ones stop amber with a label until approved (lime ring, "receipt signed"), dangerous ones turn red and drop.
- Bloom is thresholded so only held, approved and blocked calls glow. Routine calls stay dim, because colour carries the meaning.
- The legend under the copy says what each colour means. Reduced motion renders one still frame with a held call and its label.
- Theme switches reveal the new theme in a circle from the click (`lib/theme-transition.ts`). Dashboard pages rise in once per route (`.page-in`).

## Do and don't

- Do keep allowed calls grey. Don't use green for success.
- Do use lime only as a fill with ink text. Don't put lime text on a light background.
- Do set IDs, hashes and code in mono. Don't use mono for labels or headings.
- Do write headings that contain nouns. Don't use eyebrows, all-caps labels, middle-dot meta strings or arrows appended to buttons.
- Don't invent customers, logos or usage figures. Sample data appears only inside product UI.
- Never violet, never neon glow, never gradient washes.

## Known gaps

- The backend has no policy editor API beyond `/api/policies`; the dashboard Policies page reads and writes what that route supports.
- Tool permission toggles map to the real `allowed_tools` argument; the SDK has no per-tool "always ask" flag yet.
