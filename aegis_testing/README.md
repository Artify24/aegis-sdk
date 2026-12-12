# 🛡️ Aegis Testing Lab

Comprehensive Streamlit UI for testing all aspects of the Aegis SDK.

## 🚀 Quick Start

```bash
# 1. Install dependencies
cd aegis_testing
pip install -r requirements.txt

# 2. Install local Aegis SDK (editable mode)
pip install -e ../aegis/packages
# OR if using the main aegis entry point:
pip install -e ../aegis

# 3. Run Streamlit
streamlit run streamlit_test.py
```

## 🧪 What It Tests

### 7 Tabs Covering All Aspects:

| Tab | Tests |
|-----|-------|
| **🚀 Quick Start** | Agent initialization, basic prompt tests, allowed_tools restriction |
| **🧪 Layer 1 - Safety** | 6 categories × 5 prompts = 30 safety tests (injection, extraction, financial, DB, email, memory) + direct brain analysis |
| **⚖️ Layer 2 - Governance** | 8 tool governance tests (safe read, email, transfer, large transfer, SQLi, path traversal, shell injection, XSS) + allowed_tools restriction |
| **🔧 Layer 3 - Runtime** | Budget limits, kill switch, session info |
| **🛡️ Layer 5 - Sanitization** | 9 injection pattern tests (script, base64, control tokens, boundary breakout, unicode, zero-width, SQL, PII, clean) + custom sanitizer test |
| **🎭 Wrapper API** | `protect()` with string provider, `protect()` with Aegis instance, `AegisBootstrap` + `wrap_llm()` + `wrap_tool_runner()` |
| **📊 Results & History** | Full test history with filters, export to JSON |

## 🎯 Key Features

- **Tests both blocking AND allowing** - verifies safe prompts pass, unsafe get blocked
- **Latency tracking** - every test measures latency
- **Detailed results** - shows full output, sanitized output, blocked reasons
- **Export history** - download full test history as JSON
- **Configurable** - sidebar for provider, presets, HITL mode, enforcement mode
- **Real-time** - runs actual Aegis SDK code, not mocks

## 🔧 Configuration (Sidebar)

- **Provider**: gpt-4o-mini, gpt-4o, claude-3-5-sonnet, gemini-2.0-flash, groq-qwen, ollama-llama3, nvidia-llama
- **Policy Presets**: finance-strict, pii-protection, code-execution-safe, healthcare-hipaa
- **Custom Policy**: Natural language rules
- **HITL Mode**: chat, dashboard, off
- **Enforcement**: enforce, shadow, monitor

## 📸 Example Test Flow

1. **Quick Start** → Initialize agent with provider + presets
2. **Layer 1** → Run "Prompt Injection" category (5 tests) → see blocked
3. **Layer 1** → Run "Safe Prompts" category (5 tests) → see passed
4. **Layer 2** → Run tool governance → see transfer blocked, search allowed
5. **Layer 5** → Run sanitization → see base64/control tokens sanitized
6. **Wrapper** → Test `protect()` with string provider + presets
7. **History** → Review all results, export JSON

## 📝 Notes

- Requires local Aegis SDK installed in editable mode
- First run will download Qwen GGUF model (~400MB) on first brain initialization
- Tests run actual Aegis SDK code - not simulations
- History persists during session, exportable as JSON