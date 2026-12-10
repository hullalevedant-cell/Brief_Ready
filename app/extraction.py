"""Step 4 of the flow: the AI reads the message and fills the fields (LangChain + Groq)."""
from langchain_core.prompts import ChatPromptTemplate
from .llm import lc_llm
from .schemas import Extraction

SYSTEM = """You read a customer's message for a freelancer team and pull out project requirements.
Rules:
1. Fill a field ONLY if the message itself says something about it. Never guess and never use typical defaults.
2. "quote" must be copied word for word from the customer's message (one or two sentences at most).
3. "value" is a short plain summary of what the customer said, with no details added.
4. clarity is "clear" only if two different people would build the same thing from it.
   Words like modern, quickly, asap, simple, clean, similar to X, a few, some, maybe, nice to have are "vague"; say which words in vague_reason.
5. Use only the field keys listed. Skip every field the message does not mention.
6. For a reply, use the numbered open questions to match each answer to its field.
   If the reply only agrees in general (for example "ok", "sounds good") and gives no specifics, set general_agreement to true.
"""

HUMAN = """Project type: {ptype}

Fields (key: label [current status]):
{fields}

Open questions sent to the customer (empty for a first request):
{questions}

Message kind: {kind}
Customer message:
\"\"\"
{message}
\"\"\"
"""

PROMPT = ChatPromptTemplate.from_messages([("system", SYSTEM), ("human", HUMAN)])


def extract(ptype: str, fields_desc: str, message: str, kind: str, questions_text: str) -> Extraction:
    llm = lc_llm()
    payload = {"ptype": ptype, "fields": fields_desc, "questions": questions_text or "(none)",
               "kind": kind, "message": message}
    last = None
    for method in ("json_schema", "function_calling"):
        try:
            chain = PROMPT | llm.with_structured_output(Extraction, method=method)
            out = chain.invoke(payload)
            return out if isinstance(out, Extraction) else Extraction.model_validate(out)
        except Exception as e:  # try the next structured-output method
            last = e
    raise RuntimeError(f"AI extraction failed: {last}")
