# 🛡️ Aegis Demo

Standalone Streamlit playground and CLI chatbot for the Aegis SDK.

> `packages/` is **not** copied here — it lives in `../aegis/` and is
> resolved automatically via `sys.path` at runtime.

## Setup

```bash
# From this directory (demo/)
uv venv
.venv\Scripts\activate      # Windows
uv pip install -r requirements.txt
```

## Run — Streamlit UI

```bash
streamlit run demo.py
```

Opens at `http://localhost:8501`

## Run — Simple CLI Chatbot

```bash
python simple_chatbot.py
```

## Environment Variables

`.env` is already included. Keys required:

```env
GROQ_API_KEY=gsk_...
GROQ_API_KEY_AEGIS=gsk_...
SUPABASE_URL=https://...supabase.co
SUPABASE_KEY=...
GITHUB_TOKEN=github_pat_...
EMAIL_USER=your@gmail.com
EMAIL_PASSWORD=app_password
AEGIS_PROJECT_KEY=ag_...
```

## Structure

```
demo/
├── demo.py            # Streamlit UI (main app)
├── simple_chatbot.py  # CLI chatbot demo
├── main.py            # CLI launcher for streamlit
├── demotools/         # Real-world tool integrations
│   ├── tools.py       # GitHub, Email, DB, YouTube tools
│   └── provider.py    # LLM Provider adapter
├── .env               # API keys (do not commit)
├── pyproject.toml     # Dependencies
└── requirements.txt   # pip-compatible dep list

# packages/ is NOT here — resolved from ../aegis/ via sys.path
```
