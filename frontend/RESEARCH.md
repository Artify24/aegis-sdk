# Aegis web: research notes

New hero page and dashboard, built from scratch in this folder. It talks to the existing FastAPI backend in `../backend`. Status: built. Landing, dashboard (overview, requests, approvals, projects, rules, settings) and auth pages are done and browser-checked against a mock API.

Researched 2026-12-08.

## What the product has to show

Taken from the current `../frontend` and the backend routes.

| Screen | Data | Backend | In old frontend? |
|---|---|---|---|
| Overview | Executions, success / blocked / failed, tokens, cost, average latency, tools used, active projects | `GET /api/analytics/kpis` | No |
| Overview | Daily trends for tokens, cost, sessions, tools | `GET /api/analytics/charts` | No |
| Overview | Which tools agents call most | `GET /api/analytics/tool-mix` | No |
| Overview | Outcome counts (security block, policy violation, approval required / denied / expired, killed) | `GET /api/metrics` | No |
| Overview | Feed of blocked events | `GET /api/risk` | No |
| Overview | Pending approvals count, live | `GET /api/approvals/count`, WS `/api/ws/workspace/{id}` | Yes (badge only) |
| Requests | Outcome, time, request ID, summary, model, duration, tokens; project filter; live / polling / offline state | `GET /api/executions`, WS `/api/ws/project/{id}` | Yes |
| Request detail | Prompt and response; tool calls with input, output, duration, approval and Ed25519 receipt (key ID, signature); timeline; Layer 1 analysis; Layer 2 validators and policy result; governance score (5 parts x 20); planner steps and retries | `GET /api/executions/{id}` and `/timeline`, `/tool_calls`, `/governance`, `/metrics` | Yes |
| Approvals | Pending / history / all; tool, redacted arguments, risk, kind (tool approval, policy override, security override), expiry; allow or deny; admin-only security override with acknowledgement and reason; parked runs | `/api/approvals`, `/{id}/decision`, `/{id}/cancel` | Yes |
| Projects | List; create (default key shown once); detail with ID, created, request count, SDK quickstart | `/api/projects` | Yes |
| API keys | Create, disable, enable, rotate, delete | `/api/projects/{id}/keys` | Partly (no enable or rotate) |
| Policies | Plain-English rules (`with_policy(...)`) | `/api/policies` | No |
| Logs | Log entries | `/api/logs` | No |
| Workspace | Workspaces, members and roles, SSO configs | `/api/workspaces`, `/api/auth/sso/configs` | No |
| Account | MFA enrol / verify / disable, email verification | `/api/auth/mfa/*` | Yes |
| Auth | Log in (with SSO and MFA challenge), register, verify email, forgot / reset password | `/api/auth/*` | Yes |

Port these from the old frontend instead of rewriting them, because they carry security behaviour: cookie auth with CSRF and single-flight token refresh (`lib/api.ts`), the WebSocket ticket flow, outcome mapping (`lib/outcomes.ts`) and the types (`lib/types.ts`).

## Reference survey

Source: Dribbble tag `security-dashboard`. I surveyed the first 100 of 192 shots; the rest need a Dribbble account. Shot pages showed a "confirm you're human" check, so I looked at the images as the tag page serves them. These are other designers' work: use them for patterns, don't copy them.

What the category looks like: most shots are dark with neon accents, glowing globes and identical rounded cards. Light, restrained work is rare, so a light product stands out.

| Shot | What to take | What to leave |
|---|---|---|
| [Admin & Security Monitoring](https://dribbble.com/shots/27008263-Admin-Security-Monitoring-Dashboard) (same image re-posted as [27272076](https://dribbble.com/shots/27272076-Admin-Security-Monitoring-Dashboard)) | Light grey canvas, black icon rail, white cards, one accent, large light headline, small inline charts, pill-shaped actions | The world map of logins (Aegis has no location data); the stock 4-card KPI row |
| [Deadband](https://dribbble.com/shots/27839650-Deadband-cybersecurity-threat-monitoring) | Dot chart split by a baseline (blocked above, got-through below); plain event table with severity and action columns; serif wordmark with monospaced data | Monospace for all UI text; keep it for IDs, hashes and times |
| [AI Runtime Security](https://dribbble.com/shots/27772302-AI-Runtime-Security-Dashboard) | Agent in the middle, users / models / data / plug-ins around it; threats by category (prompt injection, jailbreak) | Dark neon styling |
| [Bork Agent](https://dribbble.com/shots/27360476-AI-Agent-Security-Monitoring-Dashboard) | List of connected tools with on/off toggles, which maps to tool allow-lists | Its visual polish |
| [Salesforce security](https://dribbble.com/shots/17957565-Salesforce-security) | Policies written as plain sentences with a status, e.g. "Installing applications without admin approval is not allowed" | — |
| [Stead](https://dribbble.com/shots/25907506-Cyber-Security-Dashboard) | Calm severity trend chart (critical / high / medium / low) | — |
| [Isora GRC](https://dribbble.com/shots/25617934-Isora-SaaS-GRC-Platform-UI-Redesign) | Risk matrix with severity x status cells | Generic enterprise chrome |

Hero references on this tag are weak: [this one](https://dribbble.com/shots/27590903-AI-Cybersecurity-SaaS-Website-Landing-Page-UI-Design) is the dark-blue isometric template and borrows the real company name "Sentry"; [GuardianOS](https://dribbble.com/shots/27485263-Cybersecurity-Software-Website-Design-GuardianOS) is consumer lifestyle photography. Design the hero around the product moment instead.

Naming note: [AegisAI](https://dribbble.com/shots/27624313-AegisAI-AI-Cybersecurity-Dashboard) is a cybersecurity dashboard concept with nearly our name.

## Three directions

**A. Calm control room.** Based on the Admin & Security Monitoring shot. Light canvas, black icon rail, white cards, one accent. Swap the content: the KPI row becomes executions, blocked, awaiting approval and policy violations; the map becomes an outcome trend; the approvals queue sits on the right. Hero: big headline with a real approval card as the image. Closest to the chosen taste and quickest to build. Risk: on its own it is the standard card kit and needs a signature element.

**B. Decision line.** Based on Deadband, with Stead for charts. White page; monospaced type only for IDs, hashes and timestamps. Signature chart: every agent action is a dot, allowed above the line and blocked or held below it. Signed receipts are shown as receipts (key ID, signature, argument hash). Hero: the line filling in live while an action is held, approved and stamped. Most distinctive and most on-message ("an audit trail you can prove"). Risk: custom chart work.

**C. Agent map.** Based on AI Runtime Security, with Bork Agent and Salesforce security. Topology first: the agent in the centre, tools, models and data around it, edges coloured allowed / needs approval / blocked. Includes a tool inventory with permission toggles and plain-English policy rows. Hero: an interactive map where one tool call gets intercepted. Risk: hardest to build well; the backend has tool counts but not graph edges; graphs turn into decoration quickly.

**Recommended:** A's layout, B's signature (decision line and receipts) and two content ideas from C (tool permission toggles, plain-English policies). Light theme for both hero and dashboard.

## Open decisions

1. Which direction (A, B, C or the recommended mix).
2. Light only, or light plus dark mode.
3. Hero message. Proposed: signed human approval for AI agents that touch money and data, running on your own infrastructure.
4. Design tokens. `~/.claude/DESIGN.md` describes Claude.com's brand (cream, coral, Anthropic mark), so it shouldn't be used for Aegis. Write `aegis-web/DESIGN.md` once the direction is chosen; it then takes precedence.
