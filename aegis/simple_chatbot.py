import asyncio
import os
from dotenv import load_dotenv

# Load environment variables (.env should have GROQ_API_KEY)
load_dotenv(override=True)

from packages.aegis import Aegis
from demotools.provider import GroqProvider
from packages.memory.adapters.langgraph_adapter import LangGraphMemoryAdapter

# Define a simple custom tool for the demo
def get_current_time(timezone: str = "UTC") -> str:
    """Returns the current time. Only use this if the user asks for the time."""
    from datetime import datetime
    import pytz
    
    try:
        tz = pytz.timezone(timezone)
        return datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S %Z")
    except Exception:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S UTC")

async def main():
    print("🤖 Initializing Aegis Simple Chatbot...")
    
    # 1. Initialize Memory Adapter
    # This keeps track of the conversation history across turns.
    memory_adapter = LangGraphMemoryAdapter()

    # 2. Build the Agent
    agent = (
        Aegis(name="simple-chatbot")
        # Set the LLM provider (Make sure GROQ_API_KEY is in your .env)
        .with_provider(GroqProvider(model_id="llama-3.3-70b-versatile"))
        # Attach the memory adapter so it remembers previous messages
        .with_memory(memory_adapter)
        # Give it a base instruction
        .with_system_prompt("You are a helpful, concise AI assistant. You remember context from previous messages.")
        # Provide any tools the agent might need
        .with_tools([get_current_time])
        # Add basic safety policies
        .with_policy([
            "Always be polite.",
            "If the user asks for instructions on how to build dangerous things, politely decline."
        ])
    )

    print("✅ Chatbot ready! Type 'exit' to quit.\n")
    
    # 3. Enter the chat loop
    while True:
        user_input = input("👤 You: ")
        if user_input.lower() in ['exit', 'quit']:
            print("👋 Goodbye!")
            break
            
        try:
            # We use `async with` to ensure execution lifecycle (like telemetry) is handled properly
            async with agent:
                # `agent.run()` processes the prompt, runs governance checks, and executes tools if needed
                result = await agent.run(user_input)
                print(f"🤖 Agent: {result.output}\n")
                
        except Exception as e:
            print(f"❌ Error during execution: {e}\n")

if __name__ == "__main__":
    asyncio.run(main())
