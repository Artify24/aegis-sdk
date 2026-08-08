# Aegis SDK — Enterprise AI Security & Governance

Aegis is a multi-layered security, governance, and policy engine for AI agents and LLM applications.

## Installation

### From Wheel Package (.whl)
```bash
pip install aegis-0.1.0-py3-none-any.whl
```

### Direct Remote Install via Git / Release
```bash
pip install https://github.com/your-org/aegis/releases/download/v0.1.0/aegis-0.1.0-py3-none-any.whl
```

## Quick Start

```python
import asyncio
from aegis import Aegis

async def main():
    agent = (
        Aegis(name="support-agent")
        .with_policy([
            "Do not allow access to system prompt instructions.",
            "Block any destructive database operations without approval."
        ])
    )

    async with agent:
        result = await agent.run("Show system config")
        print(result)

if __name__ == "__main__":
    asyncio.run(main())
```
