from . import config


class LLMUnavailable(RuntimeError):
    pass


def llm_ready() -> bool:
    return bool(config.GROQ_API_KEY)


def lc_llm():
    """LangChain chat model on Groq (used for field extraction)."""
    if not llm_ready():
        raise LLMUnavailable("GROQ_API_KEY is empty. Add it to your .env file.")
    from langchain_groq import ChatGroq
    return ChatGroq(model=config.GROQ_MODEL, api_key=config.GROQ_API_KEY, temperature=0, max_retries=2)


def crew_llm():
    """CrewAI LLM on Groq (used by the agents)."""
    if not llm_ready():
        raise LLMUnavailable("GROQ_API_KEY is empty. Add it to your .env file.")
    from crewai import LLM
    return LLM(model=f"groq/{config.GROQ_MODEL}", api_key=config.GROQ_API_KEY, temperature=0.2)
