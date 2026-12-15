"""Step 4 of the flow: the AI reads the message and fills the fields (LangChain + Groq)."""
from langchain_core.prompts import ChatPromptTemplate
from .llm import lc_llm
from .schemas import Extraction

SYSTEM = """You read a customer's message (English or Hinglish) for a freelancer team and pull out every project requirement mentioned.
Rules:
1. Fill a field ONLY if the message itself explicitly states a requirement for it. Never guess, infer from business type, or use defaults.
   - If the customer is only asking for a quote/timeline (e.g. "share your quote and timeline"), do NOT fill budget or deadline.
   - Do NOT fill "goal" unless an objective or success target is stated (just naming a clinic/store/app is not a goal).
   - Do NOT confuse a content-delivery date with the project launch "deadline".
   - Do NOT fill "products" unless product count/scope or who adds them is stated. Do NOT treat product-catalog upload as "content_owner" (text, images, and logo).
2. "quote" must be copied character-for-character verbatim from the customer's message (short exact substring, no paraphrasing).
3. "value" is a short plain summary of what the customer said, with no details added.
4. clarity is "clear" ONLY if two different builders would build the exact same thing from it with no follow-up questions.
   Always mark clarity as "vague" (and put the phrase in vague_reason) for:
   - Vague or relative time phrases: "before the new year", "ASAP", "soon", "quickly", "end of the month", "next week", "in a few days", "urgent", "this month", "next month", or any timeframe without a specific date.
   - Unspecified delivery/content timing or budgets without numbers: "later", "send later", "baad mein", "thoda tight", "around 25k", "ke aas paas".
   - Vague scope/design/quality words: "modern", "simple", "clean", "nice", "similar to X", "like X", "a few", "some", "basic", "standard pages", "etc.", "around", "maybe", "probably", "nice to have", "looks great", "works smoothly", "without bugs", "feels peaceful".
   - Hinglish vague/tentative phrases: "chalega" (e.g. "7 pages chalega" — tentative and does not list which pages), "jaldi", "jaldi chahiye", "fatafat", "shayed", "lagbhag", "ke aas paas", "thoda", "kuch", "baad mein", "dekh lenge", "simple sa", "acha sa", "ho sake toh".
5. Use only the field keys listed. Skip every field the message does not mention, and extract ALL fields that ARE mentioned.
6. For a reply, use the numbered open questions to match each answer to its field.
   If the reply only agrees in general (e.g. "ok", "sounds good", "haan", "theek hai", "haan theek hai", "sahi hai", "bilkul") and gives no concrete specifics, set general_agreement to true and leave items empty.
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
