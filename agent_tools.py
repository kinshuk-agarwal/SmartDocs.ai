from langchain.agents import initialize_agent, Tool
from langchain_openai import ChatOpenAI


def summarize_text(text: str) -> str:
    llm = ChatOpenAI(model="gpt-4o-mini", temperature=0.3)
    result = llm.invoke(f"Summarize this document briefly:\n\n{text}")
    return getattr(result, "content", str(result))


def generate_ticket(issue: str) -> str:
    return f"✅ Support ticket created for: {issue}"


def get_agent():
    tools = [
        Tool(name="Summarizer", func=summarize_text, description="Summarize given text"),
        Tool(
            name="TicketGenerator",
            func=generate_ticket,
            description="Generate a support ticket given an issue description",
        ),
    ]
    llm = ChatOpenAI(model="gpt-4o-mini", temperature=0)
    return initialize_agent(tools, llm, agent="zero-shot-react-description")

